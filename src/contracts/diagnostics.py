"""Shared UTF-8 diagnostic log writer for model integrations."""

import threading
from datetime import datetime, timezone
from pathlib import Path

_LOG_LOCK = threading.Lock()


def append_log(path: Path, label: str, body: bytes) -> None:
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _LOG_LOCK, path.open("a", encoding="utf-8") as stream:
        stream.write(f"\n=== {timestamp} {label} ===\n{body.decode('utf-8', errors='replace')}\n")
