"""Poetry inputs and complete performance plans."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, field_validator

from contracts import Model, SequenceEntry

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
    # Older saved plans have no interpretation; new generation requires it in validate_plan.
    interpretation: str = Field(
        default="",
        max_length=600,
        pattern=r"^[^\x00-\x1f\x7f]*$",
        description="全诗的情感基调、意境与情绪推进，作为朗诵演绎指导，不朗读。",
    )
    lines: list[PoetryLine] = Field(min_length=1, max_length=200)

    @property
    def body(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def sequence(self) -> list[SequenceEntry]:
        return [
            SequenceEntry(expression=line.expression, action=line.action) for line in self.lines
        ]


class PlanOptions(Model):
    plans: list[Poem] = Field(min_length=3, max_length=3)
