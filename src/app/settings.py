"""Windows DPAPI settings; private user-only JSON on Linux and macOS."""

import ctypes
import json
import os
import re
from ctypes import wintypes
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any

from pydantic import ValidationError

from contracts import IntegrationError
from poetry.llm import ModelConnection, ModelSettings


class SettingsError(ValueError):
    pass


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def dpapi(content: bytes, *, encrypt: bool) -> bytes:
    buffer = ctypes.create_string_buffer(content)
    source = DataBlob(len(content), ctypes.cast(buffer, ctypes.c_void_p))
    result = DataBlob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    operation.argtypes = [
        ctypes.POINTER(DataBlob),
        wintypes.LPCWSTR if encrypt else ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(DataBlob),
    ]
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


class SettingsStore:
    def __init__(self, directory: Path) -> None:
        self.path = directory / ("settings.bin" if os.name == "nt" else "settings.json")
        self.lock = Lock()
        self.config = ModelSettings()
        if self.path.exists():
            try:
                content = self.path.read_bytes()
                if os.name == "nt":
                    content = dpapi(content, encrypt=False)
                stored = json.loads(content.decode("utf-8"))
                if "api_key" in stored:  # Migrate the previous single-provider settings.
                    self.config = update_config(
                        self.config,
                        {
                            key: stored[key]
                            for key in ("base_url", "model", "api_key")
                            if key in stored
                        },
                    )
                else:
                    self.config = ModelSettings.model_validate(stored)
            except (OSError, TypeError, ValueError) as exc:
                raise SettingsError(f"无法读取本机设置。请检查设置文件权限：{self.path}") from exc

    def get(self) -> ModelSettings:
        with self.lock:
            return self.config.model_copy(deep=True)

    def save(self, data: dict) -> ModelSettings:
        with self.lock:
            new_config = update_config(self.config, data)
            encoded = new_config.model_dump_json().encode("utf-8")
            temporary_path = None
            try:
                encrypted = dpapi(encoded, encrypt=True) if os.name == "nt" else encoded
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with NamedTemporaryFile(dir=self.path.parent, delete=False) as temporary:
                    temporary_path = Path(temporary.name)
                    temporary.write(encrypted)
                temporary_path.replace(self.path)
            except OSError as exc:
                raise SettingsError("无法保存本机设置，请检查当前账户的设置目录权限。") from exc
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
            self.config = new_config
            return new_config.model_copy(deep=True)


KEY_NAMES = ("DOUBAO_SPEECH_API_KEY", "DOUBAO_AUDIO_API_KEY", "ARK_API_KEY")


def configured_key(project_root: Path) -> str:
    app_dir = project_root
    env_paths = [app_dir / ".env", app_dir.parent / "sdk" / ".env"]
    if env_file := os.getenv("POET_AUDIO_ENV_FILE"):
        env_paths.insert(0, Path(env_file))
    values: dict[str, str] = {}
    for path in env_paths:
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError) as error:
            raise IntegrationError("无法以 UTF-8 读取音频服务的 .env 配置。") from error
        for line in lines:
            name, separator, value = line.strip().removeprefix("export ").partition("=")
            name = name.strip()
            if not separator or name not in KEY_NAMES:
                continue
            value = value.strip().strip("\"'")
            if value:
                values.setdefault(name, value)
    for name in KEY_NAMES:
        if key := (os.getenv(name, "").strip() or values.get(name)):
            if not re.fullmatch(r"[!-~]+", key):
                raise IntegrationError("音频服务的 API Key 格式无效。")
            return key
    raise IntegrationError("请在 .env 中配置豆包语音控制台的 DOUBAO_SPEECH_API_KEY。")


def public_config(config: ModelSettings) -> dict[str, Any]:
    providers = {}
    for name in ("deepseek", "doubao"):
        connection = getattr(config, name)
        providers[name] = connection.model_dump(exclude={"api_key"}) | {
            "api_ready": bool(connection.api_key)
        }
    return {
        "provider": config.provider,
        "providers": providers,
        "api_ready": bool(config.connection.api_key),
    }


def update_config(existing: ModelSettings, payload: dict[str, Any]) -> ModelSettings:
    provider = payload.get("provider", existing.provider)
    if provider not in ("deepseek", "doubao"):
        raise IntegrationError("请选择 DeepSeek 或豆包。")
    values = getattr(existing, provider).model_dump()
    for key in ("base_url", "model", "api_key"):
        if key not in payload:
            continue
        value = payload[key]
        if not isinstance(value, str) or any(char in value for char in "\r\n\0"):
            raise IntegrationError("模型设置格式不正确。")
        if key != "api_key" or value.strip():
            values[key] = value.strip()
    if payload.get("clear_api_key") is True:
        values["api_key"] = ""
    try:
        connection = ModelConnection.model_validate(values)
    except ValidationError:
        raise IntegrationError("模型设置格式无效，请检查 API 地址、模型名称和密钥。") from None
    return ModelSettings.model_validate(
        existing.model_dump() | {"provider": provider, provider: connection}
    )
