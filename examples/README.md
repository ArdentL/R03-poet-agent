# 已有音频执行示例

目录包含一套《春晓》示例，先按 [README](../README.md) 安装项目，再从仓库根目录执行：

- `chunxiao.wav`：约 16 秒，24 kHz、单声道、16 位 PCM。
- `task.json`：version 2，四句的表情与可选动作序列，音频路径相对此文件。
- `task.timeline.json`：绑定该音频的停顿区间，可手动校准 `regions`。

```bash
# 仅分析，离线，不连接机器人
robot-poet analyze examples/task.json --config config/robot.json

# 上传并检查清单和链路，不播放、不驱动舵机
robot-poet run examples/task.json --config config/robot.json --check

# 执行，去掉 --yes 会先请求终端确认
robot-poet run examples/task.json --config config/robot.json --yes
```

完整文件的全部采样帧按实际停顿划分为逐句会话，每句播放一次；等本句音频、表情与动作全部结束后启动下一句，正常换句不使用 STOP。CLI 的 `action: null` 表示本句不启动身体动作。
更多格式、缓存和同步语义见 [机器人文档](../docs/robot.md)。

## 四动作衔接测试

在 Ubuntu 项目根目录运行（使用项目虚拟环境，无须安装 ROS 到本机）：

```bash
.venv/bin/python examples/action_transition_test.py
```

脚本读取 `config/robot.json`，通过 SSH 在机器人 ROS 环境执行：指向左前 → 指向右前 → 指向左边 → 欢迎。
每个动作收到 START 和 END 后立即开始下一个，中间不发送 STOP、“手垂下”或默认动作；因此可以观察现有动作脚本自身的回位段。
控制台打印相对时间、完整动作清单及状态。当前动作脚本并不保证无回位或平滑衔接。
请先暂停其他动作控制程序。Ctrl+C、心跳丢失或异常时尝试 STOP，此时保留机器人现有的回位行为。
测试不调用模型、不播放音频、不修改配置；正常结束后不额外发送复位指令。

## 全部表情两轮时长记录

在 Ubuntu 项目根目录执行：

```bash
.venv/bin/python examples/expression_duration_test.py
```

直接读取机器人 `get_expression_list` 的完整清单，不筛选，按清单顺序连续遍历两轮。
每个表情收到 START 和 END 后才执行下一个，以机器人端单调时钟记录 START→END 的实际观测秒数。
控制台和 `.robot-poet/expression-durations-时间.log` 同步记录完整清单、原始状态、轮次、表情名称、播放时长及请求到 START 的等待时长；`type=result` 是每次测量结果。
可用 `--log 路径` 指定文件，或 `--timeout 120` 调整每个表情等待上限（默认 60 秒）。超时立即结束，保留已有结果，不将超时时长当成播放时长。
运行前请暂停其他表情控制程序：表情状态协议只有名称、没有请求 ID，外部同名事件会干扰计时。时长基于 START/END 接收时间，不等同于机械姿态测量。
Ctrl+C 停止后不启动新表情，不发送 STOP 或复位；当前表情可能继续自然播放。脚本不请求音频或身体动作，不修改机器人配置；全部清单中的系统类表情也会照常请求。
