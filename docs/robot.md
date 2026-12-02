# 机器人执行与调试

先按 [README](../README.md) 安装项目，本文的命令均从仓库根目录执行。本页用于已有音频的独立执行、配置和排障。

## 单任务命令行

复制 `config/robot.example.json` 为 `config/robot.json`，填写连接信息。日常只需一条命令：

```bash
robot-poet run examples/task.json --config config/robot.json --yes
```

自动完成分析／缓存复用、峰值归一、打包、上传、实机清单与链路检查、播放、报告和清理。
去掉 `--yes` 会在预览后等待确认。任何阶段失败都停止，不自动重播。
默认报告保存在 `.robot-poet/reports/`；可用 `--report PATH` 指定。
`--keep-remote` 保留上传文件；SSH 失联、结果未知或取消时也保留远端证据。

## 任务与时间轴

音频路径相对于任务 JSON，action 省略或 null 表示不启动新动作，也不停止已有动作。

```json
{
  "version": 2,
  "audio": "./chunxiao.wav",
  "sequence": [
    {"expression": "微笑", "action": "欢迎"},
    {"expression": "伤心", "action": null},
    {"expression": "高兴", "action": "手垂下"},
    {"expression": "震惊", "action": null}
  ]
}
```

分句使用 WebRTC VAD 和相对语音电平的低谷，按 N 项序列选择 N−1 个实际停顿。
最短段长根据总时长和目标句数自动计算，VAD 窗口和检测策略由程序统一管理。
不会为了匹配数量直接等分、循环、截断或补齐；找不到足够可靠的边界时明确报错。
停顿不能保证对应语义句子，时间轴仍可试听后手工修正。

需要单独预览时（不会连接机器人）：

```bash
robot-poet analyze examples/task.json --config config/robot.json
```

默认缓存为任务旁的 `task.timeline.json`，可用 `--timeline PATH` 指定。
只编辑 `regions` 中的 `start_ms`／`end_ms`，不要改其他绑定字段。
区间须非空、有序、不重叠、不越界。相邻区间之间取停顿的中点作为 PCM 分句边界；每句独立播放，保留文件全部采样帧。
缓存绑定原始音频 SHA-256、真实 PCM 帧数、分析器版本和目标句数；
音频、算法版本或 sequence 长度改变会重新分析。只换表情／动作名称不会覆盖手工调整。
本次升级会将旧缓存重新生成为版本 2。

版本 1 使用 `segments` 指定手动时间轴，每项包含 `id`、`start_ms`、`end_ms`、`expression` 和可选 `action`。
**版本 1 同样播放完整文件，未选中范围不会跳过**，执行时会提示行为变化。
当自动分句不适用时，可直接用版本 1 指定时间。

## 自动音量与格式

播放格式固定为 **24 kHz、单声道、S16LE**；分析单独转为 16 kHz 单声道。
已有音频 CLI 任务保留完整文件的开头、句间静音和尾音；网页新生成的音频先按正文标点裁剪超长停顿（逗号、顿号最多 0.4 秒；句号、问号、感叹号最多 0.8 秒），再生成时间轴和任务包。播放时完整保留任务包中的全部采样帧，不重复采样、不额外补静音；机器人逐句播放，收到本句播放器 END 后即提交下一句音频及嘴型，不等待表情或动作。逐句提交与 Audio2Face 起播仍可能带来额外间隔。
长度根据实际 PCM 帧数读取；最多一小时、128 MiB PCM、256 句。

打包时自动将**采样峰值归一到 −1 dBFS**，既可提升偏小的音频，也可降低接近满幅的音频。
纯数字静音保持不变。原始文件和分析音频不变，播放帧数不变，不引入限幅器延迟。
预览及 job.json 记录输入峰值与实际增益；不修改机器人系统音量。
这是采样峰值归一，不是响度或真峰值标准化。
当前春晓音频由约 −8.6 dBFS 自动提升约 +7.6 dB。

FFmpeg 优先使用系统 PATH，找不到时使用依赖中附带的可执行文件，无需手工填写虚拟环境路径。
仅在需要指定某个 FFmpeg 时设置 `audio.ffmpeg`，其余音频／分句参数不再暴露在 robot.json。

## 精简配置

必需配置只有 SSH 和机器人环境信息，示例：

```json
{
  "ssh": {"host": "robot-ssh-alias", "user": "robot-user"},
  "remote": {
    "ros_setup": "/opt/ros/humble/setup.bash",
    "interfaces_setup": "/opt/nezhahal/install/local_setup.bash",
    "work_dir": "/tmp/robot-poet-jobs",
    "domain_id": 100,
    "container": "nezhahal-nx"
  }
}
```

`remote.container` 可选。填写时上传、执行、清理均通过 `docker exec -i` 在同一容器进行；
ROS setup、python、work_dir 都是容器内路径。不填写时直接在 SSH 宿主机执行。
接口 setup 需要包含已有的 `dgrobot_msgs`、`hal_interfaces` 和 `head_msgs`。
不安装机器人依赖，不修改机器人配置，不重启机器人服务。

可选的 SSH 配置：port（22）、identity_file、known_hosts_file、connect_timeout（10 秒）。
本机密钥文件支持 `~` 和相对配置文件目录的路径，使用 BatchMode 和严格主机密钥检查。
可选的 remote 配置：python（python3）、dds_profile。远端文件路径须是绝对 POSIX 路径。

仅在实际需要校准时添加 `playback`：

| 参数 | 默认值 | 含义 |
|---|---:|---|
| expression_offset_ms | 0 | 按句排队模式要求为 0 |
| action_offset_ms | 0 | 按句排队模式要求为 0 |
| start_timeout | 30 s | 等待播放器 START 的上限 |
| end_timeout | 120 s | 本句 START＋本句音频时长后等待 END 的额外上限 |
| action_timeout | 30 s | 本句表情及动作实际发出请求到自然 END 的上限，不计排队等待 |
| discovery_timeout | 10 s | 执行前等待现有链路 |
| service_timeout | 5 s | 单个异步服务请求上限 |
| lease_timeout | 10 s | SSH 心跳租约 |

按句排队模式不使用时间轴偏移；两个 offset 必须为 0，非零值在发送控制前明确拒绝。
旧 gain_db、analysis、sample_rate／channels、chunk_ms／send_interval_ms 及废弃缓冲参数已移除；
本仓库配置已迁移。其他旧配置请按示例删除这些字段，未知字段和错误类型会明确拒绝。

## 机器人行为

```text
DialogueCtrl（逐句 PCM，每句独立唯一 dialogue_id）
  → /dgrobot/dialogue_ctrl → Audio2Face
  → /dgrobot/dialogue_ctrl_audio2face（音频＋口型）→ s1_control_center
      ├─ /s1/gateway/audio_sync_data → 已有播放器
      └─ /head_node/gateway/audio_face_clip → 已有头节点
```

只接受 `/dgrobot/dialogue_status` 中匹配当前句 dialogue_id 的播放器 START／END。
本句播放器 END 后即提交下一句音频与对应嘴型；表情和身体动作不阻塞语音接播。
表情与身体动作按句成组排队：对应句已收到播放器 START，且上一组表情、身体动作均自然结束并确认服务受理后，才异步发送本组请求。积压的组依次顺延，不覆盖或跳过；`head_command` 不带 LOCAL 打断，身体只发 START。
全篇语音结束后继续执行剩余队列，所有表情、动作自然结束才报告任务成功。
服务受理不表示播放完成。缺少表情或动作完成事件时，语音可以继续，但后续表情／动作仍等待；达到本组执行超时则报 unknown 并停止。缺播放器 END 则不接播下一句。任何失败均不自动重播。
表情协议只有表情名称、没有请求 ID，因此仅在本组已发出且收到同名 START 后接受同名 END；运行期间应避免其他程序控制同一表情通道。

机器人完整能力仍为九个动作，CLI 可执行已有任务中的九个动作，`action: null` 表示本句不请求身体动作。
网页诗词规划只使用五个动作：默认_body、指向左前、指向右前、指向左边、指向右边；每句必选一个，不能为 null。
情绪强度按默认_body < 指向左前/右前 < 指向左边/右边选择，不要求逐句递增。
执行前通过 get_action_list 和表情清单动态核对实机能力。

正常句间不发送 STOP，不打断未结束的音频、表情或身体动作。动作脚本自身包含的回位段仍会完整播放。
取消、信号、SSH 心跳丢失或失败时仍尽力打断音频与身体动作；异常 STOP 保留机器人默认回位行为，受理不代表机械回位完成。
再次下发时复制已准备任务包，更新执行副本的运行脚本与协议资源，源产物不覆盖；旧方案若不满足五动作规则，网页要求重新生成；每句至少 3 秒仅通过 TTS 提示词要求，不在生成后或下发前硬性校验。

头部眉毛掩码补丁及回滚步骤见 [补丁说明](../patches/README.md)。
补丁只交付在仓库，需要人工应用并重新加载头节点；其余头实例不受影响。

## 任务包边界

`src/robot/model.py` 的 Pydantic 模型定义任务、机器人配置和任务包；`src/contracts/` 定义共享数据，
其中 `wire.py` 提供标准库 JSON 校验和哈希。`src/app/preparation.py` 串联音频处理与任务包装配，
`src/robot/client.py` 负责共享执行生命周期，网页和 CLI 均调用它。
本地导出任务包 JSON Schema，机器人无需安装 Pydantic。上传文件只有 `audio.wav`、`job.json`、
`job.schema.json`、`remote.py` 和 `wire.py`。远端执行器只依赖机器人现有 ROS 环境及 Python 标准库。

```bash
robot-poet run examples/task.json --config config/robot.json --check
robot-poet prepare examples/task.json --config config/robot.json --output output/demo
python -S output/demo/remote.py --bundle output/demo --validate
```

`--check` 查询清单和链路，不发送播放或舵机控制。`prepare` 与 `--validate` 完全离线。
