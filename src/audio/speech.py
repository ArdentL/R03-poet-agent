"""Text-to-audio integration for the Doubao Speech HTTP API."""

import base64
import json
import re
import wave
from http.client import HTTPException
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from contracts import IntegrationError
from contracts.diagnostics import append_log

from .pauses import cap_punctuation_pauses
from .processing import robot_wav

ENDPOINT = "https://openspeech.bytedance.com/api/v3/tts/create"
MODEL = "seed-audio-1.0"
PROMPT_LIMIT = 3000
RESPONSE_LIMIT = 16 * 1024 * 1024
DIALOGUE_LOG = Path("llm.log")
REFERENCE_AUDIO = "references/speaker1_system_ready.wav"
REFERENCE_INSTRUCTION = (
    "参考 @音频1 的音色朗诵；仅参考音色，不朗读参考音频内容。朗诵内容、情感与节奏遵循以下要求：\n\n"
)


class NoApiRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def synthesize(prompt: str, api_key: str, *, spoken_text: str | None = None) -> bytes:
    if not prompt.strip() or len(REFERENCE_INSTRUCTION) + len(prompt) > PROMPT_LIMIT:
        raise ValueError(f"音频提示词（含默认参考音色说明）须为 1 到 {PROMPT_LIMIT} 个字符。")
    try:
        reference_audio = files("audio").joinpath(REFERENCE_AUDIO).read_bytes()
    except OSError:
        raise IntegrationError("无法读取默认参考音频，请重新安装项目后重试。") from None
    payload = {
        "model": MODEL,
        "text_prompt": REFERENCE_INSTRUCTION + prompt,
        "references": [{"audio_data": base64.b64encode(reference_audio).decode("ascii")}],
        "audio_config": {
            "format": "wav",
            "sample_rate": 24000,
            "speech_rate": -20,
        },
    }
    if spoken_text is not None:
        payload["audio_config"]["enable_subtitle"] = True
    request = Request(
        ENDPOINT,
        method="POST",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Api-Key": api_key,
            "X-Api-Request-Id": str(uuid4()),
        },
    )
    append_log(DIALOGUE_LOG, "TTS PROMPT", payload["text_prompt"].encode("utf-8"))
    try:
        with build_opener(NoApiRedirect()).open(request, timeout=300) as response:
            raw = response.read(RESPONSE_LIMIT + 1)
    except HTTPError as error:
        with error:
            status = error.code
            log_id = error.headers.get("X-Tt-Logid", "")
            try:
                details = json.loads(error.read(8192).decode("utf-8"))
            except (ValueError, OSError, HTTPException):
                details = {}
        service_code = details.get("code") if isinstance(details, dict) else None
        if status == 401:
            message = "豆包语音 API Key 验证失败（HTTP 401），请在 .env 配置豆包语音控制台的 DOUBAO_SPEECH_API_KEY。"
        elif status == 403:
            message = "豆包语音权限不足（HTTP 403），请在这把 Key 所属项目的「开通管理」确认已开通豆包音频生成模型 1.0，并检查 Key 的访问权限。"
        elif status == 429:
            message = "豆包语音请求过于频繁（HTTP 429），请稍后重试。"
        else:
            message = f"豆包语音请求失败（HTTP {status}）。"
        if type(service_code) is int:
            message += f" 服务错误码 {service_code}。"
        if re.fullmatch(r"[A-Za-z0-9-]{1,100}", log_id):
            message += f" 日志 ID：{log_id}"
        raise IntegrationError(message) from None
    except (OSError, URLError, HTTPException):
        raise IntegrationError("连接豆包语音失败或超时，请检查网络后重试。") from None
    if len(raw) > RESPONSE_LIMIT:
        raise IntegrationError("豆包语音返回的音频超过大小限制。")
    try:
        result = json.loads(raw.decode("utf-8"))
        if not isinstance(result, dict):
            raise ValueError()
        code = result.get("code")
        if type(code) is int and code != 0:
            raise IntegrationError(f"豆包语音生成失败，服务错误码 {code}。")
        audio = base64.b64decode(result.get("audio") or result.get("data") or "", validate=True)
        audio = robot_wav(audio)
    except IntegrationError:
        raise
    except (ValueError, TypeError, wave.Error, EOFError) as error:
        raise IntegrationError("豆包语音未返回有效的 WAV 音频，需为 24 kHz、16 位 PCM。") from error
    if spoken_text is not None:
        audio = cap_punctuation_pauses(audio, spoken_text, result.get("subtitle"))
    return audio
