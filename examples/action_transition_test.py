"""Run four body actions without STOP or a neutral action between them."""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

ACTIONS = ['默认_body', '默认_body', '默认_body', '默认_body']


def run_on_robot() -> int:
    import select

    import rclpy
    from hal_interfaces.msg import HalUnifiedMsg
    from hal_interfaces.srv import HalUnifiedCall

    cancelled = threading.Event()
    completed: set[str] = set()
    started: set[str] = set()
    failed: set[str] = set()
    active: str | None = None
    origin = time.monotonic()
    prefix = "transition-test-" + uuid4().hex

    def log(text: str) -> None:
        print(f"[{time.monotonic() - origin:6.2f}s] {text}", flush=True)

    def watch() -> None:
        last = time.monotonic()
        while not cancelled.is_set():
            if time.monotonic() - last > 5:
                cancelled.set()
                return
            if select.select([sys.stdin], [], [], 0.2)[0]:
                if sys.stdin.readline().strip() != "heartbeat":
                    cancelled.set()
                    return
                last = time.monotonic()

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, lambda *_: cancelled.set())
    threading.Thread(target=watch, daemon=True).start()
    rclpy.init()
    node = rclpy.create_node("poet_action_transition_test")
    client = node.create_client(HalUnifiedCall, "/hal/unified/call")

    def event(message: Any) -> None:
        if message.msg_type != "servo_status" or not message.action_id.startswith(prefix):
            return
        status = int(message.status)
        log(f"状态 action_id={message.action_id} status={status}（1=START，4=END，5=FAIL）")
        if status == 1:
            started.add(message.action_id)
        elif status == 4:
            completed.add(message.action_id)
        elif status == 5:
            failed.add(message.action_id)

    subscription = node.create_subscription(HalUnifiedMsg, "/hal/unified/event", event, 100)

    def tick(deadline: float) -> None:
        if cancelled.is_set():
            raise InterruptedError("测试已停止或本地心跳丢失")
        if time.monotonic() >= deadline:
            raise TimeoutError("等待服务或动作 START/END 超时")
        rclpy.spin_once(node, timeout_sec=0.02)

    def call(command: str, strings: list[str], ints: list[int]) -> Any:
        request = HalUnifiedCall.Request()
        request.cmd, request.str_args, request.int_args = command, strings, ints
        future = client.call_async(request)
        deadline = time.monotonic() + 5
        while not future.done():
            tick(deadline)
        response = future.result()
        if response is None or not response.success:
            raise RuntimeError(f"{command} 被拒绝：{response.message if response else '无响应'}")
        return response

    try:
        deadline = time.monotonic() + 10
        while not client.service_is_ready():
            tick(deadline)
        available = list(call("get_action_list", [], []).str_results)
        log(f"机器人完整动作清单：{json.dumps(available, ensure_ascii=False)}")
        missing = set(ACTIONS) - set(available)
        if missing:
            raise RuntimeError(f"机器人缺少动作：{sorted(missing)}")
        # Allow the event subscription to discover its publisher before the first START.
        deadline = time.monotonic() + 5
        while node.count_publishers("/hal/unified/event") == 0:
            tick(deadline)
        log("开始测试：仅发送 START，逐个等待 END；中间不发送 STOP 或复位动作。")
        for index, name in enumerate(ACTIONS, 1):
            active = f"{prefix}/{index}"
            log(f"执行 {index}/4：{name}")
            call("servo_action", [active, name], [1])
            deadline = time.monotonic() + 30
            while active not in completed:
                if active in failed:
                    raise RuntimeError(f"动作失败：{name}")
                tick(deadline)
            if active not in started:
                raise RuntimeError(f"{name} 收到 END，但没有收到 START")
            active = None
        log("四个动作均已上报 END。默认姿势是否出现，请结合实机观察。")
        return 0
    except Exception as exc:
        log(f"测试中止：{exc}")
        return 1
    finally:
        if active is not None:
            # Only cancellation/failure sends STOP; retain the robot's existing return behavior.
            log("异常或取消：发送一次 STOP；机器人可能按现有配置回默认姿势。")
            request = HalUnifiedCall.Request()
            request.cmd, request.str_args, request.int_args = "servo_action", [active, ""], [2]
            future = client.call_async(request)
            deadline = time.monotonic() + 2
            while not future.done() and time.monotonic() < deadline:
                rclpy.spin_once(node, timeout_sec=0.02)
        node.destroy_subscription(subscription)
        node.destroy_node()
        rclpy.shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config/robot.json"))
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from robot.model import load_config
    from robot.transport import ros_command, ssh_args

    config = load_config(args.config)
    source = Path(__file__).read_text(encoding="utf-8")
    command = ros_command(config, [config.remote.python, "-u", "-c", source, "--on-robot"])
    print("测试顺序：" + " → ".join(ACTIONS), flush=True)
    print("请暂停其他动作控制程序；Ctrl+C 停止。此测试不播放音频、不修改机器人配置。", flush=True)
    with subprocess.Popen(
        ssh_args(config) + [command], stdin=subprocess.PIPE, text=True, encoding="utf-8"
    ) as process:
        try:
            while process.poll() is None:
                assert process.stdin is not None
                process.stdin.write("heartbeat\n")
                process.stdin.flush()
                time.sleep(0.5)
        except (KeyboardInterrupt, BrokenPipeError):
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.terminate()
        return process.wait()


if __name__ == "__main__":
    sys.exit(run_on_robot() if sys.argv[1:] == ["--on-robot"] else main())
