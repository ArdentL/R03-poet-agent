# Robot Poet · 机器人吟诗

输入诗词题目，分三步让机器人完成朗诵、口型、表情和身体动作：

1. **生成方案**：DeepSeek 或豆包一次输出每句的正文、语气、表情和动作。
2. **生成音频**：程序将正文与语气注入 TTS，生成 WAV，分析实际停顿并准备任务包。
3. **下发机器人**：复用已准备的音频和动作序列，不再调用模型或重新合成。

正常流程只调用一次文本模型。模型遗漏动作或返回无效方案时，退回错误重新生成，最多三次，不自动补写。

## 快速开始

需要 Python 3.10+、能连接机器人的 OpenSSH，以及已开通的文本模型和豆包语音服务。
命令均从仓库根目录执行。

```bash
python -m venv .venv
```

激活虚拟环境：Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1`；WSL／Linux 使用 `source .venv/bin/activate`。

```bash
python -m pip install -r requirements.txt
```

1. 将 [机器人配置示例](config/robot.example.json) 复制为 `config/robot.json`，填写连接信息。SSH 需要已有密钥和已确认的主机密钥；配置在实际运行服务的 Windows 或 WSL 环境中。
2. 将 [.env.example](.env.example) 复制为根目录 `.env`，填写语音服务的 `DOUBAO_SPEECH_API_KEY`。
3. 启动本地服务：

   ```bash
   python server.py
   ```

4. 打开 [http://127.0.0.1:8747](http://127.0.0.1:8747)，在「模型设置」选择 DeepSeek 或豆包、保存文本 API Key，再按页面三个按钮操作。Windows 也可双击根目录的「启动诗词智能体.cmd」。

豆包文本模型默认 `doubao-seed-2-1-turbo-260628`，DeepSeek 默认 `deepseek-flash`。两家配置分别保存；文本服务与语音服务使用各自的凭据。
不要直接打开 HTML 文件；页面需要由本地服务提供。

## 仓库导航

```text
.
├── server.py                 # 网页启动入口，保留 python server.py 用法
├── 启动诗词智能体.cmd         # Windows 双击启动
├── poet_app/                 # 创作台：结构化方案 → 音频 → 三阶段编排
│   ├── server.py             # HTTP 路由、会话与本地服务
│   ├── performance.py        # 三阶段后台任务、取消、状态与文件保存
│   ├── poetry.py             # 逐句方案模型、生成校验、TTS 文本组装
│   ├── llm.py                # DeepSeek／豆包文本接口及模型连接设置
│   ├── speech.py             # 豆包语音合成、WAV 校验与单声道转换
│   ├── settings.py           # 本地凭据存储与旧设置迁移
│   └── static/               # HTML、JavaScript、CSS
├── robot_poet/               # 音频处理、SSH 上传、机器人执行与独立 CLI
│   ├── model.py              # 任务、配置、时间轴及任务包模型
│   ├── analysis.py           # 实际停顿检测
│   ├── audio.py              # 转码、峰值归一、时间轴缓存与打包
│   ├── client.py             # CLI、执行生命周期与报告
│   ├── transport.py          # SSH、能力查询、心跳、上传和清理
│   ├── remote.py             # 机器人侧 ROS 执行器
│   └── wire.py               # 标准库 JSON 校验与传输契约
├── config/                   # 机器人配置示例；robot.json 为本地文件
├── examples/                 # 一套春晓 WAV、任务 JSON 和可编辑时间轴
├── patches/                  # 头部口型／眉眼通道补丁、回滚及操作说明
├── docs/                     # 使用指南与机器人技术文档
└── tests/                    # 离线回归，按模块对应命名
```

`poet_app` 调用 `robot_poet`，机器人执行层不依赖网页或云端模型。
根目录 `.env`、`config/robot.json`、`.robot-poet/` 的位置保持不变。

## 使用与运行数据

- [使用指南](docs/usage.md)：模型设置、三步操作、音频约束、本地保存。
- [机器人执行与调试](docs/robot.md)：CLI、配置、时间轴、ROS 链路、执行状态和报告。
- [头部补丁说明](patches/README.md)：运维应用及回滚流程。
- [独立执行示例](examples/README.md)：不调用文本或语音模型，使用已有音频。

每个网页任务保存在 `.robot-poet/performances/<任务ID>/`，包括 `performance.json`、`tts-prompt.txt`、
`audio.wav`、`task.json`、`task.timeline.json`、`bundle/` 和执行后的 `report.jsonl`。
刷新恢复当前状态，不会自动进入下一步；重复请求不重复合成或重播，结果未知也不自动重试。
历史任务与本地配置不属于源码，不随此次目录整理移动。

Windows 模型设置以 DPAPI 加密保存在 `%LOCALAPPDATA%\PoetryDesk\settings.bin`；
Linux／WSL 保存在 `~/.config/poetrydesk/settings.json`（支持 `XDG_CONFIG_HOME`），使用仅当前用户可读写的权限。

## 开发与验证

```bash
python -m unittest discover -s tests -v
python -m pip install ruff
python -m ruff check .
python -m ruff format --check .
```

测试不访问收费接口、不连接机器人、不驱动舵机，覆盖模型协议、凭据迁移、语音格式、三阶段复用、取消及重复请求保护。

## 当前边界

单次音频最多 120 秒；TTS 提示词最多 3000 字符。机器人播放 24 kHz、单声道、16 位 PCM WAV。
时间轴依据真实停顿生成，强配乐、连读或漏读可能影响诗句对应；找不到足够停顿时明确停止。
只填题目时请核对模型提供的原文、作者和朝代，或直接粘贴已核验原文。
