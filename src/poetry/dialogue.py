"""Public conversation entries without model prompts or raw plan responses."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, ValidationError

from contracts import Model


class DialogueEntry(Model):
    actor: Literal["generator", "validator"]
    attempt: int = Field(ge=1, le=3)
    candidate: int | None = Field(default=None, ge=1, le=3)
    status: Literal["complete", "passed", "rejected"] = "complete"
    content: str = ""
    issues: list[str] = Field(default_factory=list)


def validation_summary(error: ValueError) -> str:
    """Describe invalid fields without echoing the raw model input."""
    if not isinstance(error, ValidationError):
        return str(error)
    descriptions = []
    labels = {
        "missing": "缺少必填字段。",
        "json_invalid": "返回内容不是完整、合法的 JSON。",
        "extra_forbidden": "包含不支持的字段。",
    }
    errors = error.errors(include_url=False, include_input=False)
    for issue in errors[:8]:
        location = ".".join(str(part) for part in issue["loc"])
        message = labels.get(issue["type"], issue["msg"])
        descriptions.append(f"{location}：{message}" if location else message)
    if len(errors) > 8:
        descriptions.append(f"另有 {len(errors) - 8} 处格式问题。")
    return "\n".join(descriptions)
