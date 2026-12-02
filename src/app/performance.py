"""Generate three plans, select one explicitly, then synthesize and execute it."""

from __future__ import annotations

import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from audio.speech import synthesize
from contracts import ExecutionEvent, Model
from contracts.wire import JsonObject
from poetry.dialogue import DialogueEntry
from poetry.llm import ModelSettings
from poetry.model import Poem, PoetrySpec
from poetry.planning import generate_plans, render_prompt, validate_actions
from robot.bundle import execution_bundle
from robot.client import inventory, run_job
from robot.model import AutomaticTask, load_config

from .preparation import prepare
from .settings import configured_key
from .storage import PerformanceStore

JOB_ID = re.compile(r"job-[0-9a-f]{32}")
TERMINAL = {"succeeded", "failed", "cancelled", "unknown"}
SETTLED = TERMINAL | {"ready", "audio_ready"}
State = Literal[
    "generating",
    "ready",
    "synthesizing",
    "preparing",
    "audio_ready",
    "checking",
    "playing",
    "finishing",
    "succeeded",
    "failed",
    "cancelled",
    "unknown",
]
Stage = Literal["generate", "audio", "play"]


class StageRequest(Model):
    id: str = Field(pattern=r"^job-[0-9a-f]{32}$")


class PlanSelection(Model):
    plan_index: int = Field(ge=0, le=2)


class ActionProgress(Model):
    name: str
    state: str


class Performance(Model):
    version: Literal[4] = 4
    id: str = Field(pattern=r"^job-[0-9a-f]{32}$")
    spec: PoetrySpec
    state: State = "generating"
    message: str = "正在读取实机能力并生成 3 个候选方案…"
    plans: list[Poem] = Field(default_factory=list, max_length=3)
    selected_plan: int | None = Field(default=None, ge=0, le=2)
    plan: Poem | None = None
    dialogue: list[DialogueEntry] = Field(default_factory=list)
    audio_ready: bool = False
    controls_possible: bool = False
    audio_attempt: StageRequest | None = None
    requests: dict[str, Stage] = Field(default_factory=dict)
    actions: dict[str, ActionProgress] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def migrate_single_plan(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("version") == 3:
            data = dict(data)
            data["version"] = 4
            data["plans"] = [data["plan"]] if data.get("plan") else []
            data["selected_plan"] = 0 if data.get("plan") else None
            data["dialogue"] = [
                entry
                for entry in data.get("dialogue", [])
                if entry.get("actor") in {"generator", "validator"}
            ]
            data["dialogue"] = [
                entry | {"content": "结构与规则校验通过。"}
                if entry.get("actor") == "validator" and entry.get("status") == "passed"
                else entry
                for entry in data["dialogue"]
            ]
            if data.get("state") == "ready":
                data["message"] = "已恢复原有方案，可继续生成音频或重新生成 3 个方案。"
        return data

    @model_validator(mode="after")
    def consistent_selection(self) -> Performance:
        if self.selected_plan is None:
            if self.plan is not None or self.audio_ready:
                raise ValueError("请先选择一个方案。")
        elif self.selected_plan >= len(self.plans) or self.plan != self.plans[self.selected_plan]:
            raise ValueError("已选方案与候选方案不一致。")
        return self


class PerformanceManager:
    """Reuse completed stages; each explicit request runs once with independent artifacts."""

    def __init__(
        self,
        directory: Path,
        config_path: Path,
        *,
        project_root: Path,
        store: PerformanceStore | None = None,
    ) -> None:
        self.store = store if store is not None else PerformanceStore(directory)
        self.project_root = project_root
        self.config_path = config_path
        self.lock = threading.RLock()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.current: Performance | None = None
        for data in self.store.records():
            if data.get("version") not in {3, 4}:
                continue  # Keep old artifacts on disk; they cannot be replayed through the new API.
            job = Performance.model_validate(data)
            if job.state not in SETTLED:
                job.state = "unknown" if job.controls_possible else "cancelled"
                job.message = "上次运行中断，未自动恢复；请确认机器人状态。"
                self.store.save(job)
            elif data.get("version") == 3:
                self.store.save(job)
            self.current = job

    def get(self, job_id: str | None = None) -> Performance | None:
        with self.lock:
            if job_id is None or (self.current is not None and self.current.id == job_id):
                return self.current.model_copy(deep=True) if self.current else None
            if JOB_ID.fullmatch(job_id) is None:
                raise ValueError("任务 ID 无效。")
            return Performance.model_validate(self.store.load(job_id))

    def generate(self, data: JsonObject, llm: ModelSettings) -> Performance:
        spec = PoetrySpec.model_validate({key: value for key, value in data.items() if key != "id"})
        job = Performance(id=data.get("id"), spec=spec)
        if not (spec.topic or (spec.kind == "existing" and spec.source_text)):
            raise ValueError("请填写诗词题目、创作主题或原文。")
        with self.lock:
            if self.store.exists(job.id):
                previous = self.get(job.id)
                assert previous is not None
                if previous.spec != spec:
                    raise ValueError("该请求 ID 已用于其他方案。")
                return previous
            self._idle()
            if not llm.connection.api_key:
                raise ValueError("请先在模型设置中填写当前服务的 API Key。")
            load_config(self.config_path)
            self.current = job
            self._update()
            self._launch("generate", llm)
            return job.model_copy(deep=True)

    def audio(self, job_id: str, request_id: str) -> Performance:
        return self._advance(job_id, "audio", request_id)

    def select(self, job_id: str, plan_index: int) -> Performance:
        selection = PlanSelection(plan_index=plan_index)
        with self.lock:
            self._idle()
            if self.current is None or self.current.id != job_id:
                raise ValueError("请使用当前任务选择方案。")
            job = self.current
            if job.state not in SETTLED or selection.plan_index >= len(job.plans):
                raise ValueError("候选方案尚未就绪或所选方案不存在。")
            if selection.plan_index == job.selected_plan:
                return job.model_copy(deep=True)
            plan = job.plans[selection.plan_index]
            self.store.save_prompt(job.id, render_prompt(job.spec, plan))
            self._update(
                selected_plan=selection.plan_index,
                plan=plan,
                state="ready",
                audio_ready=False,
                audio_attempt=None,
                controls_possible=False,
                actions={},
                message=f"已选择方案 {selection.plan_index + 1}，请生成音频。",
            )
            assert self.current is not None
            return self.current.model_copy(deep=True)

    def play(self, job_id: str, request_id: str) -> Performance:
        return self._advance(job_id, "play", request_id)

    def _advance(self, job_id: str, stage: Stage, request_id: str) -> Performance:
        request = StageRequest(id=request_id)
        with self.lock:
            if self.current is None or self.current.id != job_id:
                raise ValueError("请使用当前方案继续操作。")
            job = self.current
            if request.id in job.requests:
                if job.requests[request.id] != stage:
                    raise ValueError("该请求 ID 已用于其他步骤。")
                return job.model_copy(deep=True)
            self._idle()
            if job.state not in SETTLED:
                raise ValueError("已有步骤正在执行，请等待完成或停止。")
            if job.plan is None:
                raise ValueError("请先选择一个方案。")
            if stage == "play" and not job.audio_ready:
                raise ValueError("请先为已选方案生成音频。")
            load_config(self.config_path)
            if stage == "audio":
                configured_key(self.project_root)
            changes: dict[str, Any] = {
                "state": "synthesizing" if stage == "audio" else "checking",
                "message": "正在合成音频…" if stage == "audio" else "正在上传并检查机器人…",
                "requests": job.requests | {request.id: stage},
                "controls_possible": False,
                "actions": {},
            }
            self._update(**changes)
            self._launch(stage, request_id=request.id)
            return self.current.model_copy(deep=True)

    def audio_content(self, job: Performance) -> bytes:
        return self.store.read_audio(job.id, job.audio_attempt.id if job.audio_attempt else None)

    def _idle(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            raise ValueError("已有步骤正在执行，请等待完成或停止。")

    def _launch(
        self, stage: Stage, llm: ModelSettings | None = None, request_id: str | None = None
    ) -> None:
        assert self.current is not None
        self.cancel_event = threading.Event()
        self.worker = threading.Thread(
            target=self._work,
            args=(self.current.model_copy(deep=True), stage, llm, self.cancel_event, request_id),
            name="robot-performance",
            daemon=True,
        )
        self.worker.start()

    def cancel(self, job_id: str) -> Performance:
        with self.lock:
            job = self.get(job_id)
            if job is None:
                raise ValueError("任务不存在。")
            if self.current is not None and job.id == self.current.id and job.state not in SETTLED:
                self.cancel_event.set()
                self._update(message="正在停止；生成中的服务请求返回后不会继续执行。")
                return self.current.model_copy(deep=True)
            return job

    def close(self) -> None:
        self.cancel_event.set()
        if self.worker is not None:
            self.worker.join(timeout=6)

    def _update(self, **changes: Any) -> None:
        with self.lock:
            assert self.current is not None
            self.current = Performance.model_validate(self.current.model_dump() | changes)
            self.store.save(self.current)

    def _append_dialogue(self, entry: DialogueEntry) -> None:
        with self.lock:
            assert self.current is not None
            self._update(dialogue=[*self.current.dialogue, entry])

    def _work(
        self,
        job: Performance,
        stage: Stage,
        llm: ModelSettings | None,
        cancel: threading.Event,
        request_id: str | None = None,
    ) -> None:
        outcome: str | None = None
        detail = ""
        cleanup_warning = ""

        def checkpoint() -> None:
            if cancel.is_set():
                raise InterruptedError("任务已取消。")

        def on_event(event: ExecutionEvent) -> None:
            nonlocal outcome, detail, cleanup_warning
            kind, state = event.kind, event.state
            if kind == "job" and state in TERMINAL:
                outcome, detail = state, event.error
            elif kind == "local" and state in {"unknown", "cancelled", "upload_failed"}:
                outcome = "failed" if state == "upload_failed" else state
                detail = event.error
            elif kind == "local" and state == "cleanup_failed":
                cleanup_warning = "远端文件清理失败，已保留报告。"
            elif kind == "player":
                last_audio_ended = (
                    state == "END"
                    and job.plan is not None
                    and event.segment_id == f"sentence-{len(job.plan.lines):04d}"
                )
                self._update(
                    state="finishing" if last_audio_ended else "playing",
                    message="机器人正在吟诗…"
                    if state == "START"
                    else "朗诵结束，等待剩余表情和动作完成…"
                    if last_audio_ended
                    else "本句朗诵结束，正在接播下一句…",
                )
            elif kind == "segment" and state == "running":
                assert job.plan is not None
                match = re.fullmatch(r"sentence-(\d+)", event.segment_id)
                if match and 0 <= (index := int(match[1]) - 1) < len(job.plan.lines):
                    self._update(message=f"正在吟诵：{job.plan.lines[index].text}")
            elif kind == "action":
                current = self.get()
                assert current is not None
                self._update(
                    actions=current.actions
                    | {event.action_id: ActionProgress(name=event.name, state=state)}
                )

        try:
            checkpoint()
            config = load_config(self.config_path)
            if stage == "generate":
                assert llm is not None
                capabilities = inventory(config)
                checkpoint()
                plans = generate_plans(
                    job.spec,
                    capabilities,
                    llm,
                    cancel,
                    on_progress=lambda message: self._update(message=message),
                    on_dialogue=self._append_dialogue,
                )
                checkpoint()
                self._update(plans=plans, state="ready", message="3 个方案已生成，请选择一个继续。")
            elif stage == "audio":
                assert job.plan is not None and request_id is not None
                validate_actions(job.plan)
                files = self.store.create_attempt(job.id, request_id)
                audio = synthesize(
                    render_prompt(job.spec, job.plan),
                    configured_key(self.project_root),
                    spoken_text=job.plan.body,
                )
                checkpoint()
                self.store.save_audio(files, audio)
                self._update(state="preparing", message="正在检测实际停顿并准备表演…")
                task = AutomaticTask(version=2, audio="audio.wav", sequence=job.plan.sequence)
                self.store.save_task(files, task)
                with tempfile.TemporaryDirectory(prefix="prepare-", dir=files.directory) as scratch:
                    prepared = prepare(
                        task,
                        files.directory,
                        config,
                        files.bundle,
                        Path(scratch),
                        job.id,
                        files.timeline,
                    )
                if prepared.audio.frames / prepared.audio.sample_rate > 120:
                    raise ValueError("生成音频超过 120 秒，未发送给机器人。")
                checkpoint()
                self._update(
                    state="audio_ready",
                    audio_ready=True,
                    audio_attempt=StageRequest(id=request_id),
                    message="音频已生成，可试听后下发机器人。",
                )
            else:
                assert request_id is not None
                assert job.plan is not None
                validate_actions(job.plan)
                source = self.store.files(
                    job.id, job.audio_attempt.id if job.audio_attempt else None
                )
                files = self.store.create_attempt(job.id, request_id)
                prepared = execution_bundle(
                    source.bundle, files.bundle, request_id, config.playback
                )
                checkpoint()
                self._update(controls_possible=True)
                result = run_job(
                    config,
                    files.bundle,
                    prepared,
                    files.archive,
                    files.report,
                    cancel=cancel,
                    on_event=on_event,
                )
                state = result.state
                detail, cleanup_warning = result.error, result.cleanup_warning
                message = {
                    "succeeded": "吟诗与动作已完成。",
                    "cancelled": "已请求停止，机械回位完成不作推定。",
                    "unknown": "机器人执行结果未知，未自动重播；请确认实机状态。",
                    "failed": "执行失败，未自动重播。",
                }[state]
                self._update(
                    state=state, message=" ".join(filter(None, [message, detail, cleanup_warning]))
                )
        except Exception as exc:
            current = self.get()
            unknown = current is not None and current.controls_possible and outcome not in TERMINAL
            state = outcome or (
                "unknown" if unknown else "cancelled" if cancel.is_set() else "failed"
            )
            self._update(state=state, message=f"{exc}；未自动重播。" if unknown else str(exc))
