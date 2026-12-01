"""Play every reported expression twice and log observed START-to-END durations."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


def run_on_robot(timeout: float) -> int:
    import os
    import select
    import signal

    import rclpy
    from hal_interfaces.msg import HalUnifiedMsg
    from hal_interfaces.srv import HalUnifiedCall

    cancelled = threading.Event()
    current: dict[str, Any] | None = None
    results: list[dict[str, Any]] = []
    origin = time.monotonic()
    prefix = "expression-test-" + uuid4().hex

    def record(kind: str, **data: Any) -> None:
        print(json.dumps({
            "type": kind, "elapsed_seconds": round(time.monotonic() - origin, 6), **data,
        }, ensure_ascii=False), flush=True)

    def watch() -> None:
        pending = b""
        last = time.monotonic()
        while not cancelled.is_set():
            if time.monotonic() - last > 5:
                cancelled.set()
                return
            if select.select([sys.stdin.buffer], [], [], 0.2)[0]:
                chunk = os.read(sys.stdin.fileno(), 4096)
                if not chunk:
                    cancelled.set()
                    return
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    if line != b"heartbeat":
                        cancelled.set()
                        return
                    last = time.monotonic()

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, lambda *_: cancelled.set())
    threading.Thread(target=watch, daemon=True).start()
    rclpy.init()
    node = rclpy.create_node("poet_expression_duration_test")
    client = node.create_client(HalUnifiedCall, "/hal/unified/call")

    def event(message: Any) -> None:
        if message.msg_type != "expression_status":
            return
        now = time.monotonic()
        name, status = message.expr_expression, int(message.expr_status)
        record("expression_status", expression=name, status=status)
        if current is None or name != current["expression"]:
            return
        if status == 1 and current["start"] is None:
            current["start"] = now
        elif status == 4 and current["start"] is not None and current["end"] is None:
            current["end"] = now

    subscription = node.create_subscription(HalUnifiedMsg, "/hal/unified/event", event, 100)

    def tick(deadline: float) -> None:
        if cancelled.is_set():
            raise InterruptedError("测试已取消或 SSH 心跳丢失；不再启动新表情")
        if time.monotonic() >= deadline:
            raise TimeoutError("等待服务或表情 START/END 超时，不推定表情已完成")
        rclpy.spin_once(node, timeout_sec=0.02)

    def call(command: str, strings: list[str]) -> Any:
        request = HalUnifiedCall.Request()
        request.cmd, request.str_args = command, strings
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
        while not client.service_is_ready() or node.count_publishers("/hal/unified/event") == 0:
            tick(deadline)
        expressions = list(call("get_expression_list", []).str_results)
        if not expressions:
            raise RuntimeError("机器人返回了空表情清单")
        record("inventory", expressions=expressions, count=len(expressions), rounds=2)
        for round_number in (1, 2):
            for index, name in enumerate(expressions, 1):
                # Drain queued events with no active measurement between commands.
                current = None
                until = time.monotonic() + 0.3
                while time.monotonic() < until:
                    tick(until + 1)
                current = {
                    "round": round_number, "index": index, "expression": name,
                    "request": time.monotonic(), "start": None, "end": None,
                }
                record("requested", round=round_number, index=index, expression=name)
                task_id = f"{prefix}/{round_number}/{index}"
                # Empty interrupt_level: wait for natural completion between expressions.
                call("head_command", [task_id, name, "", "", "", "", "", ""])
                deadline = current["request"] + timeout
                while current["end"] is None:
                    tick(deadline)
                result = {
                    "round": round_number, "index": index, "expression": name,
                    "play_seconds": round(current["end"] - current["start"], 6),
                    "request_to_start_seconds": round(current["start"] - current["request"], 6),
                    "start_monotonic": current["start"], "end_monotonic": current["end"],
                }
                results.append(result)
                record("result", **result)
                current = None
        record("complete", measured=len(results), rounds=2)
        return 0
    except Exception as exc:
        record("error", message=str(exc), current=current, measured=len(results))
        return 1
    finally:
        cancelled.set()
        # Do not add a reset expression or body command that would contaminate measurements.
        node.destroy_subscription(subscription)
        node.destroy_node()
        rclpy.shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config/robot.json"))
    parser.add_argument("--timeout", type=float, default=60, help="每个表情等待 START/END 的秒数")
    parser.add_argument("--log", type=Path, help="日志文件路径，默认 .robot-poet 下按时间命名")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout 必须大于 0")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from robot.model import load_config
    from robot.transport import ros_command, ssh_args

    config = load_config(args.config)
    logfile = args.log or Path(".robot-poet") / (
        "expression-durations-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".log"
    )
    logfile.parent.mkdir(parents=True, exist_ok=True)
    command = ros_command(config, [
        config.remote.python, "-u", "-c", Path(__file__).read_text(encoding="utf-8"),
        "--on-robot", str(args.timeout),
    ])
    print(f"日志：{logfile.resolve()}", flush=True)
    print("遍历全部表情两轮；按实际收到的 START→END 计时。请暂停其他表情控制程序。", flush=True)
    print("Ctrl+C 结束测试；不发复位或 STOP，当前表情可能继续自然播放。", flush=True)
    stop = threading.Event()
    with logfile.open("x", encoding="utf-8") as log, subprocess.Popen(
        ssh_args(config) + [command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
    ) as process:
        def heartbeat() -> None:
            try:
                while not stop.is_set() and process.poll() is None:
                    assert process.stdin is not None
                    process.stdin.write("heartbeat\n")
                    process.stdin.flush()
                    stop.wait(0.5)
            except OSError:
                pass

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            assert process.stdout is not None
            for line in process.stdout:
                log.write(line)
                log.flush()
                print(line, end="", flush=True)
            return process.wait()
        except KeyboardInterrupt:
            print("已停止心跳，机器人端将结束测试。已完成记录保留在日志。", flush=True)
            return 130
        finally:
            stop.set()
            thread.join(timeout=1)
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.terminate()


if __name__ == "__main__":
    sys.exit(run_on_robot(float(sys.argv[2])) if sys.argv[1:2] == ["--on-robot"] else main())
