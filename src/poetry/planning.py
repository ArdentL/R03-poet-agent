"""Plan generation, validation, narration rendering and bounded correction."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from importlib.resources import files

from contracts import RobotInventory

from .dialogue import DialogueEntry, validation_summary
from .llm import ModelSettings, call_model
from .model import POETRY_FORMS, PlanOptions, Poem, PoetrySpec

CODE_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.IGNORECASE | re.DOTALL)
NARRATION_LIMIT = 3000
PERFORMANCE_ACTIONS = frozenset({"指向右前", "指向右边", "指向左前", "指向左边", "默认_body"})
DISABLED_EXPRESSIONS = frozenset({"休眠", "关机", "四处张望", "自我介绍", "自检", "高频眨眼"})


def validate_actions(poem: Poem) -> None:
    if any(line.action not in PERFORMANCE_ACTIONS for line in poem.lines):
        raise ValueError(
            "遗漏身体动作或使用了不允许的动作：每句必须从指向右前、指向右边、"
            "指向左前、指向左边、默认_body中选择，不能为 null。请重新生成方案。"
        )


def performance_capabilities(inventory: RobotInventory) -> RobotInventory:
    actions = sorted(set(inventory.actions) & PERFORMANCE_ACTIONS)
    if not actions:
        raise ValueError("机器人没有可用的身体表演动作，请检查动作清单。")
    return RobotInventory(
        expressions=[name for name in inventory.expressions if name not in DISABLED_EXPRESSIONS],
        actions=actions,
    )


def render_prompt(spec: PoetrySpec, poem: Poem) -> str:
    """TTS receives only narration content and directions, never robot control labels."""
    parts = [
        spec.voice,
        spec.soundscape,
        (
            f"整体情感与意境（仅作演绎指导，不朗读）：{poem.interpretation}"
            if poem.interpretation.strip()
            else ""
        ),
        "只朗诵逐句语气说明后引号内的诗句，不读整体解读、语气说明、标题、作者或解说，不漏读、不重复。"
        "保持指定音色，情绪强弱与节奏以整体解读及逐句语气为准。"
        "语速自然，每句之间清晰停顿约半秒，背景音不遮盖人声。",
        "每一句诗句的实际朗诵时长至少 3 秒，不含句间停顿；短句舒展吐字和气息，"
        "不要靠加长静音、重复或添加文字凑时长。",
    ]
    minimum_seconds = 3 * len(poem.lines)
    if minimum_seconds > 120:
        raise ValueError("每句至少 3 秒且整首不超过 120 秒，最多支持 40 句。")
    if spec.target_seconds is not None:
        if spec.target_seconds < minimum_seconds:
            raise ValueError(
                f"每句至少 3 秒，{len(poem.lines)} 句的目标时长不能少于 {minimum_seconds} 秒。"
            )
        parts.append(f"整段朗诵约 {spec.target_seconds} 秒，保持自然语速和完整正文。")
    for line in poem.lines:
        parts.append(f"语气：{line.direction}\n{json.dumps(line.text, ensure_ascii=False)}")
    prompt = "\n\n".join(filter(None, parts))
    if len(prompt) > NARRATION_LIMIT:
        raise ValueError(
            "正文、整体解读与语气等组成的 TTS 提示词超过 3000 字符，请缩短篇幅或演绎说明。"
        )
    return prompt


def validate_plan(spec: PoetrySpec, poem: Poem, inventory: RobotInventory) -> None:
    validate_actions(poem)
    disabled = sorted({line.expression for line in poem.lines} & DISABLED_EXPRESSIONS)
    if disabled:
        raise ValueError(f"方案包含已禁用的表情：{'、'.join(disabled)}。请重新生成方案。")
    if not poem.interpretation.strip():
        raise ValueError("方案必须包含非空的整体情感与意境解读（interpretation）。")
    if not all(line.text.strip() and line.direction.strip() for line in poem.lines):
        raise ValueError("每一句必须包含正文和语气。")
    if any(
        line.expression not in inventory.expressions
        or (line.action is not None and line.action not in inventory.actions)
        for line in poem.lines
    ):
        raise ValueError("方案包含机器人不支持的表情或动作。")
    if spec.kind == "existing" and spec.source_text:
        if "".join(poem.body.split()) != "".join(spec.source_text.split()):
            raise ValueError("逐句正文必须完整保留输入原文及标点，不得漏句、改写或重复。")
    if spec.kind == "original" and (poem.author != "原创" or poem.era):
        raise ValueError("原创作品 author 必须为原创，era 必须为空。")
    render_prompt(spec, poem)


def generate_plans(
    spec: PoetrySpec,
    inventory: RobotInventory,
    llm: ModelSettings,
    cancel: threading.Event,
    *,
    on_progress: Callable[[str], None] | None = None,
    on_dialogue: Callable[[DialogueEntry], None] | None = None,
) -> list[Poem]:
    capabilities = performance_capabilities(inventory)
    instruction = files("poetry").joinpath("prompts/planning.md").read_text(encoding="utf-8")
    request = spec.model_dump() | {
        "体裁规则": POETRY_FORMS[spec.form][1],
        **capabilities.model_dump(),
    }
    messages = [
        {"role": "system", "content": instruction},
        {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
    ]
    for attempt in range(3):
        if cancel.is_set():
            raise InterruptedError("任务已取消。")
        if on_progress:
            operation = "生成" if attempt == 0 else "重写"
            on_progress(f"生成智能体正在{operation} 3 个候选方案（第 {attempt + 1}/3 次）…")
        raw = call_model(llm, messages, max_tokens=32768).strip()
        if cancel.is_set():
            raise InterruptedError("任务已取消。")
        fence = CODE_FENCE.fullmatch(raw)
        response = fence.group(1) if fence else raw
        try:
            plans = PlanOptions.model_validate_json(response).plans
            for index, poem in enumerate(plans, 1):
                try:
                    validate_plan(spec, poem, capabilities)
                except ValueError as exc:
                    raise ValueError(f"方案 {index}：{exc}") from exc
            if len({poem.model_dump_json() for poem in plans}) != 3:
                raise ValueError("必须提供 3 个不同的方案，不能重复。")
        except ValueError as exc:
            detail = validation_summary(exc)
            feedback = f"方案未通过检查：{detail}"
            if on_dialogue:
                on_dialogue(
                    DialogueEntry(
                        actor="validator",
                        attempt=attempt + 1,
                        status="rejected",
                        content="候选方案校验未通过。"
                        + ("请重写后重新校验。" if attempt < 2 else "已达到重写次数上限。"),
                        issues=[detail],
                    )
                )
        else:
            if on_dialogue:
                for index, poem in enumerate(plans, 1):
                    on_dialogue(
                        DialogueEntry(
                            actor="generator",
                            attempt=attempt + 1,
                            candidate=index,
                            content=poem.interpretation,
                        )
                    )
                on_dialogue(
                    DialogueEntry(
                        actor="validator",
                        attempt=attempt + 1,
                        status="passed",
                        content="3 个方案均通过结构与规则校验，请手动选择一个继续。",
                    )
                )
            return plans
        if attempt == 2:
            raise ValueError(f"方案连续三次未通过检查：{feedback}")
        messages.extend(
            [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": f"{feedback} 请重新生成包含 3 个完整方案的 JSON。"},
            ]
        )
    raise AssertionError("Unreachable")
