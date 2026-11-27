# 已有音频执行示例

目录包含一套《春晓》示例，命令从仓库根目录执行：

- `chunxiao.wav`：约 16 秒，24 kHz、单声道、16 位 PCM。
- `task.json`：version 2，四句的表情与可选动作序列，音频路径相对此文件。
- `task.timeline.json`：绑定该音频的停顿区间，可手动校准 `regions`。

```bash
# 仅分析，离线，不连接机器人
python -m robot_poet analyze examples/task.json --config config/robot.json

# 上传并检查清单和链路，不播放、不驱动舵机
python -m robot_poet run examples/task.json --config config/robot.json --check

# 执行，去掉 --yes 会先请求终端确认
python -m robot_poet run examples/task.json --config config/robot.json --yes
```

完整文件只播放一次；`action: null` 不启动新动作，也不停止已有动作。
更多格式、缓存和同步语义见 [机器人文档](../docs/robot.md)。
