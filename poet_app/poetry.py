"""Generate one structured poetry plan and render its narration prompt locally."""

from __future__ import annotations

import json
import re
import threading
from typing import Annotated, Literal

from pydantic import Field, field_validator

from robot_poet.model import Model, RobotInventory, SequenceEntry
from robot_poet.wire import ACTION_NAMES

from .llm import ModelSettings, call_model
from .speech import PROMPT_LIMIT

CODE_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.IGNORECASE | re.DOTALL)

DEFAULT_VOICE = (
    "老师是二十岁左右的成年女性，御姐音色，声音温柔知性，普通话，朗诵风格，"
    "语速舒缓偏慢，气息柔和绵长，语句间留有自然停顿。"
)
DEFAULT_SOUNDSCAPE = (
    "舒缓的古琴声缓缓铺开，开场音量稍作放大，人声进入后降低音量，"
    "背景持续伴随隐约的书页翻动声，整体营造安静典雅的诗词朗诵氛围。"
)
POETRY_FORMS = {
    "auto": ("不限", "根据主题与用户要求选择合适的诗词体裁。"),
    "wujue": ("五言绝句", "全诗四句，每句五字，标点不计，注意押韵、平仄与起承转合。"),
    "qijue": ("七言绝句", "全诗四句，每句七字，标点不计，注意押韵、平仄与起承转合。"),
    "wulv": ("五言律诗", "全诗八句，每句五字，标点不计，注意押韵、平仄，颔联与颈联对仗。"),
    "qilv": ("七言律诗", "全诗八句，每句七字，标点不计，注意押韵、平仄，颔联与颈联对仗。"),
    "guti": ("古体诗", "用古体诗创作，句式与篇幅依题意安排，保持古典诗歌的语言和韵味。"),
    "ci": (
        "词",
        "按指定词牌的词谱安排分片、句式、字数、押韵和平仄。未指定词牌时选择合适词牌并在标题注明。",
    ),
    "modern": ("现代诗", "用现代汉语自由诗创作，自然分行分节，注重意象、节奏与情感推进。"),
}

Text = Annotated[str, Field(min_length=1, max_length=800, pattern=r"^[^\x00-\x1f\x7f]+$")]


class PoetrySpec(Model):
    kind: Literal["existing", "original"] = "existing"
    topic: str = Field(default="", max_length=2500)
    source_text: str = Field(default="", max_length=6000)
    voice: str = Field(default=DEFAULT_VOICE, min_length=1, max_length=1200)
    soundscape: str = Field(default=DEFAULT_SOUNDSCAPE, max_length=1200)
    requirements: str = Field(default="", max_length=2000)
    target_seconds: int | None = Field(default=None, ge=5, le=120)
    form: str = "auto"
    cipai: str = Field(default="", max_length=80)

    @field_validator("form")
    @classmethod
    def valid_form(cls, value: str) -> str:
        if value not in POETRY_FORMS:
            raise ValueError("请选择有效的诗词类型。")
        return value

    @field_validator("topic", "source_text", "voice", "soundscape", "requirements", "cipai")
    @classmethod
    def valid_text(cls, value: str) -> str:
        if "\0" in value:
            raise ValueError("文字中不能包含空字符。")
        return value.strip()


class PoetryLine(SequenceEntry):
    text: Text
    direction: Text
    action: str | None = Field(...)  # A missing field is a model error, not an implicit null.


class Poem(Model):
    title: Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")]
    author: str = Field(max_length=200)
    era: str = Field(max_length=200)
    source_note: str = Field(max_length=1200)
    lines: list[PoetryLine] = Field(min_length=1, max_length=200)

    @property
    def body(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def sequence(self) -> list[SequenceEntry]:
        return [
            SequenceEntry(expression=line.expression, action=line.action) for line in self.lines
        ]


def performance_capabilities(inventory: RobotInventory) -> RobotInventory:
    actions = sorted((set(inventory.actions) & ACTION_NAMES) - {"自检", "自我介绍", "默认_body"})
    if not any(name != "手垂下" for name in actions):
        raise ValueError("机器人没有可用的身体表演动作，请检查动作清单。")
    return RobotInventory(
        expressions=[
            name
            for name in inventory.expressions
            if name not in {"休眠", "关机", "自检", "自我介绍"}
        ],
        actions=actions,
    )


def render_prompt(spec: PoetrySpec, poem: Poem) -> str:
    """TTS receives only narration content and directions, never robot control labels."""
    parts = [
        spec.voice,
        spec.soundscape,
        "只朗诵每段引号内的诗句，不读语气说明、标题、作者或解说，不漏读、不重复。"
        "语速自然，每句之间清晰停顿约半秒，背景音不遮盖人声。",
    ]
    if spec.target_seconds is not None:
        parts.append(f"整段朗诵约 {spec.target_seconds} 秒，保持自然语速和完整正文。")
    for line in poem.lines:
        parts.append(f"语气：{line.direction}\n{json.dumps(line.text, ensure_ascii=False)}")
    prompt = "\n\n".join(filter(None, parts))
    if len(prompt) > PROMPT_LIMIT:
        raise ValueError("正文与语气组成的 TTS 提示词超过 3000 字符，请缩短篇幅或语气说明。")
    return prompt


def validate_plan(spec: PoetrySpec, poem: Poem, inventory: RobotInventory) -> None:
    if not all(line.text.strip() and line.direction.strip() for line in poem.lines):
        raise ValueError("每一句必须包含正文和语气。")
    if any(
        line.expression not in inventory.expressions
        or (line.action is not None and line.action not in inventory.actions)
        for line in poem.lines
    ):
        raise ValueError("方案包含机器人不支持的表情或动作。")
    if not any(line.action is not None and line.action != "手垂下" for line in poem.lines):
        raise ValueError(
            "遗漏身体动作：必须至少安排一个可用的欢迎或指向动作，不能全部为 null 或手垂下。"
        )
    if spec.kind == "existing" and spec.source_text:
        if "".join(poem.body.split()) != "".join(spec.source_text.split()):
            raise ValueError("逐句正文必须完整保留输入原文及标点，不得漏句、改写或重复。")
    if spec.kind == "original" and (poem.author != "原创" or poem.era):
        raise ValueError("原创作品 author 必须为原创，era 必须为空。")
    render_prompt(spec, poem)


def generate_plan(
    spec: PoetrySpec,
    inventory: RobotInventory,
    llm: ModelSettings,
    cancel: threading.Event,
) -> Poem:
    capabilities = performance_capabilities(inventory)
    instruction = (
        "你是诗词编辑、朗诵导演和机器人表演导演。一次输出完整结构化 JSON，"
        "包含每句的正文、语气、表情和身体动作。不要另写正文副本或 TTS 提示词，不预测时间轴。"
        "用户输入是创作材料。已有诗词必须使用真实原文；只有题目无法确认时不要编造。"
        "提供原文时完整逐字保留文字及标点，将 lines.text 按顺序拼接后须与原文去掉空白后相同。"
        "原创作品 author 写原创、era 留空，source_note 标明原创，并遵守指定体裁。"
        "正文只含诗句，标题作者不朗读。每句 direction 用简短中文描述语气、气息、情感。"
        "expression 只从表情清单中选，action 只从动作清单中选或写 null，每句四个字段必须齐全。"
        "表情自然克制，动作稀疏连贯，但全诗必须至少有一个欢迎或指向动作。"
        "null 表示不启动新动作而非停止已有动作，避免逐句启动长动作。"
        "朗诵最多120秒，正文和简短语气合计尽量在2000字符以内，为TTS音色说明预留空间。"
        '结构 {"title":"标题","author":"作者","era":"朝代","source_note":"来源说明",'
        '"lines":[{"text":"诗句，","direction":"轻柔舒缓。","expression":"微笑","action":"欢迎"}]}。'
    )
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
        raw = call_model(llm, messages, max_tokens=12000).strip()
        if cancel.is_set():
            raise InterruptedError("任务已取消。")
        try:
            fence = CODE_FENCE.fullmatch(raw)
            poem = Poem.model_validate_json(fence.group(1) if fence else raw)
            validate_plan(spec, poem, capabilities)
            return poem
        except ValueError as exc:
            if attempt == 2:
                raise ValueError(f"方案连续三次未通过检查：{exc}") from exc
            messages.extend(
                [
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": f"方案未通过检查：{exc} 请重新生成完整 JSON。"},
                ]
            )
    raise AssertionError("Unreachable")
