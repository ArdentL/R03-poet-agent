"""Compose local services, paths and entry points."""

import argparse
import os
import secrets
import sys
import webbrowser
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

from .performance import PerformanceManager
from .server import PoetryHandler
from .settings import SettingsError, SettingsStore


def main() -> int:
    parser = argparse.ArgumentParser(description="诗词智能体 · 本地诗词朗诵台")
    parser.add_argument(
        "--project-root", type=Path, default=Path.cwd(), help="配置与运行数据目录，默认当前目录"
    )
    parser.add_argument("--port", type=int, default=8747)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--robot-config", type=Path)
    args = parser.parse_args()
    project_root = args.project_root.expanduser().resolve()
    config_path = args.robot_config or project_root / "config" / "robot.json"
    default_data = (
        Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "PoetryDesk"
        if os.name == "nt"
        else Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "poetrydesk"
    )
    try:
        store = SettingsStore(args.data_dir or default_data)
        if args.data_dir is None and not store.path.exists():
            # Import existing credentials once; new settings contain only model connections.
            legacy = default_data.with_name("StoryDesk" if os.name == "nt" else "storydesk")
            if (legacy / store.path.name).exists():
                store.config = SettingsStore(legacy).get()
                store.save({})
        performances = PerformanceManager(
            project_root / ".robot-poet" / "performances",
            config_path,
            project_root=project_root,
        )
        handler = partial(
            PoetryHandler, store=store, token=secrets.token_urlsafe(32), performances=performances
        )
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    except (OSError, SettingsError) as exc:
        print(f"诗词智能体启动失败：{exc}", file=sys.stderr)
        return 1

    with server:
        url = f"http://127.0.0.1:{server.server_port}"
        print(f"诗词智能体已启动 · {url}\n关闭此窗口或按 Ctrl+C 可以退出。", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            performances.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
