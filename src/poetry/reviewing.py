"""Independent plan review with a validated decision and actionable feedback."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from importlib.resources import files
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from contracts import IntegrationError, Model, RobotInventory

from .dialogue import DialogueEntry, validation_summary
from .llm import ModelSettings, call_model
from .model import POETRY_FORMS, Poem, PoetrySpec

ReviewText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=800)]


class PlanReview(Model):
    approved: bool
    summary: ReviewText
    issues: list[ReviewText] = Field(max_length=10)

    @model_validator(mode="after")
    def consistent_decision(self) -> PlanReview:
        if self.approved and self.issues:
            raise ValueError("通过时 issues 必须为空。")
        if not self.approved and not self.issues:
            raise ValueError("打回时 issues 必须包含具体问题与修改建议。")
        return self


def review_plan(
    spec: PoetrySpec,
    poem: Poem,
    inventory: RobotInventory,
    llm: ModelSettings,
    cancel: threading.Event,
    *,
    generation_attempt: int = 1,
    on_dialogue: Callable[[DialogueEntry], None] | None = None,
) -> PlanReview:
    instruction = files("poetry").joinpath("prompts/reviewing.md").read_text(encoding="utf-8")
    request = {
        "需求": spec.model_dump(),
        "体裁规则": POETRY_FORMS[spec.form][1],
        "可用能力": inventory.model_dump(),
        "待点评方案": poem.model_dump(),
    }
    messages = [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
    ]
    for attempt in range(3):
        if cancel.is_set():
            raise InterruptedError("任务已取消。")
        raw = call_model(llm, messages, max_tokens=4096).strip()
        if cancel.is_set():
            raise InterruptedError("任务已取消。")
        try:
            review = PlanReview.model_validate_json(raw)
        except ValueError as exc:
            detail = validation_summary(exc)
            if on_dialogue:
                on_dialogue(
                    DialogueEntry(
                        actor="reviewer",
                        attempt=generation_attempt,
                        status="invalid",
                        content="本次点评格式校验未通过。"
                        + ("正在重新点评。" if attempt < 2 else "已停止评审。"),
                        issues=[detail],
                    )
                )
            if attempt == 2:
                raise IntegrationError(
                    f"点评智能体连续三次返回无效点评，方案未通过：{detail}"
                ) from exc
            messages.extend(
                [
                    {"role": "assistant", "content": raw},
                    {
                        "role": "user",
                        "content": f"点评输出未通过校验：{detail} 请重新点评同一方案，输出完整 JSON。",
                    },
                ]
            )
        else:
            if on_dialogue:
                on_dialogue(
                    DialogueEntry(
                        actor="reviewer",
                        attempt=generation_attempt,
                        status="passed" if review.approved else "rejected",
                        content=review.summary,
                        issues=review.issues,
                    )
                )
            return review
    raise AssertionError("Unreachable")
