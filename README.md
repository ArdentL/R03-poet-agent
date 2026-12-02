# Robot Poet · 机器人吟诗

输入诗词题目，分三步让机器人完成朗诵、口型、表情和身体动作：

1. **生成并选择方案**：一次请求生成 3 个完整方案，分别包含整体解读、正文、语气、表情和动作；规则校验通过后，由用户手动选择一个。
2. **生成音频**：程序将正文与语气注入 TTS，生成 WAV，按标点裁剪过长停顿（逗号、顿号最多 0.4 秒，句号、问号、感叹号最多 0.8 秒），再分析实际停顿并准备任务包。
3. **下发机器人**：复用已准备音频，本句语音结束后接播下一句及嘴型；表情和动作按句成组排队，上一组自然结束后执行下一组，不以 STOP 换句。

正常流程只调用一次文本模型，使用当前选定的 DeepSeek 或豆包配置，一次返回 3 个候选方案。结构或规则校验失败时返回错误并重新生成整组，最多尝试三次。候选方案不会默认选中，手动选择后才可生成音频；切换方案会使旧音频失效，需重新合成。

## 快速开始

需要 Python 3.10+、能连接机器人的 OpenSSH，以及已开通的文本模型和豆包语音服务。
命令均从仓库根目录执行。

```bash
python -m venv .venv
```

激活虚拟环境：Windows PowerShell 使用 `.\.venv\Scripts\Activate.ps1`；WSL／Linux 使用 `source .venv/bin/activate`。

```bash
python -m pip install -e .
```

1. 将 [机器人配置示例](config/robot.example.json) 复制为 `config/robot.json`，填写连接信息。SSH 需要已有密钥和已确认的主机密钥；配置在实际运行服务的 Windows 或 WSL 环境中。
2. 将 [.env.example](.env.example) 复制为根目录 `.env`，填写语音服务的 `DOUBAO_SPEECH_API_KEY`。
3. 启动本地服务：

   ```bash
   poet-app
   ```

4. 打开 [http://127.0.0.1:8747](http://127.0.0.1:8747)，在「模型设置」选择 DeepSeek 或豆包、保存文本 API Key，再按页面三个按钮操作。Windows 也可双击根目录的「启动诗词智能体.cmd」。

豆包文本模型默认 `doubao-seed-2-1-turbo-260628`，DeepSeek 默认 `deepseek-flash`。两家配置分别保存；文本服务与语音服务使用各自的凭据。
不要直接打开 HTML 文件；页面需要由本地服务提供。

## 仓库导航

```text
.
├── 启动诗词智能体.cmd         # Windows 双击启动
├── src/                      # 源码根目录，按四个业务模块组织
│   ├── app/                  # 网页/CLI、三阶段编排、存储、设置与启动组装
│   ├── poetry/               # 诗词方案模型、生成校验、提示词与文本模型接入
│   ├── audio/                # TTS、WAV/转码、峰值处理、停顿检测与时间轴
│   ├── robot/                # 任务包、能力查询、SSH 执行与独立 runtime/
│   └── contracts/            # 共享数据与可独立部署的标准库 wire.py
├── config/                   # 机器人配置示例；robot.json 为本地文件
├── examples/                 # 一套春晓 WAV、任务 JSON 和可编辑时间轴
├── patches/                  # 头部口型／眉眼通道补丁、回滚及操作说明
├── pyproject.toml            # 依赖、安装入口与开发工具配置
├── docs/                     # 使用指南与机器人技术文档
└── tests/                    # 离线回归，按模块对应命名
```

项目只通过 `pyproject.toml` 管理依赖和入口。安装后使用 `poet-app` 启动网页，使用 `robot-poet` 处理已有音频；运行 `robot-poet --help` 查看子命令。
网页默认从当前目录读取 `.env`、`config/robot.json` 并在 `.robot-poet/` 保存表演记录；从其他目录启动时使用 `poet-app --project-root 项目目录`。

## 技术架构

目录按职责划分模块，层次通过调用方向约束。上层入口调用流程服务，流程服务调用功能模块，功能模块再调用各自的底层实现。

| 模块 | 数据与职责 | 主要接口 |
| --- | --- | --- |
| `app` | 表演状态、阶段请求、互斥与幂等、取消与恢复、设置和记录存储 | `PerformanceManager`、`preparation.analyze_task/prepare` |
| `poetry` | 诗词需求与三个候选方案、正文和动作规则、提示词、整组生成校验与有限重试 | `planning.generate_plans/render_prompt` |
| `audio` | 语音合成、WAV 校验与转换、峰值归一、真实停顿与时间轴缓存 | `speech.synthesize`、`analysis.analyze`、`processing.normalize_peak` |
| `robot` | 机器人配置、任务与任务包、实机能力、上传执行、租约与远端调度 | `client.inventory/run_job`、`bundle.build_bundle/execution_bundle` |

三个功能模块 `poetry`、`audio`、`robot` 不相互导入，也不依赖 `app`。它们通过服务接口接收数据、完成本次调用并返回结果，不自行触发下一阶段。
`contracts/` 定义跨模块共享的数据：表演提示、能力、时间段、音频产物和执行事件；模块私有模型留在对应模块。
`contracts/wire.py` 提供可独立部署的标准库协议支持，不依赖本机应用或 Pydantic。

### 控制流

```mermaid
flowchart TD
    Web[网页入口] --> Flow[app.performance 三阶段编排]
    Flow --> Cap[robot.client 查询实机能力]
    Flow --> Plan[poetry.planning 生成与校验]
    Flow --> Speech[audio.speech 合成]
    Flow --> Prep[app.preparation 准备流程]
    CLI[CLI 已有音频入口] --> Prep
    Prep --> Audio[audio 分析与音频处理]
    Prep --> Bundle[robot.bundle 装配任务包]
    Flow --> Execute[robot.client 执行生命周期]
    CLI --> Execute
    Execute --> Transport[robot.transport SSH 与心跳]
```

网页按用户操作推进三个阶段；CLI 复用已有音频进入分析、准备和执行，无须调用文本模型或 TTS。
准备流程放在 `app.preparation`，由它组合音频处理和机器人打包，避免音频模块承担设备协议职责。
`bootstrap` 负责配置路径和服务组装；TTS 接收显式密钥，音频分析只接收音频参数，不接收 SSH/ROS 配置。

机器人进度通过回调上报。`robot.client` 保存原始 JSONL，转换为结构化 `ExecutionEvent`，最终返回 `ExecutionResult`。
`app` 将事件映射为表演状态；CLI 负责日志与退出码，功能模块不直接操作页面或终端。

### 数据流

```mermaid
flowchart TD
    Input[诗词需求 + 可用能力] --> Generate[生成智能体：3 个完整方案]
    Generate --> Validate{结构与规则校验}
    Validate -->|通过| Choose[用户手动选择一个方案]
    Validate -->|失败，返回错误| Generate
    Choose --> Plan[已选方案]
    Plan --> Narration[正文与语气组成朗诵提示]
    Narration --> WAV[TTS WAV]
    WAV --> Audio[格式规范化、实际停顿检测、峰值归一]
    Audio --> Prepared[播放音频、元数据、实际时间段]
    Plan --> Cues[表情与动作序列]
    Prepared --> Bundle[绑定时间段与控制序列，生成任务包]
    Cues --> Bundle
    Bundle --> Runtime[机器人执行器]
    Runtime --> Events[原始报告、执行事件与结果]
    Events --> State[表演记录与界面状态]
```

TTS 不接收机器人控制标签，模型不预测时间轴。自动任务根据实际停顿或缓存生成时间段；手动任务直接提供时间段。
模型返回 `plans` 数组，恰好包含三个完整、不同的方案；每个方案独立通过原文保留、动作与表情能力、朗诵提示长度等规则校验。已有作品通过演绎形成差异，原创作品也可在立意与正文上形成差异。生成提示词保存在 `src/poetry/prompts/planning.md`。任务保存候选方案与选中索引；用户选择后才形成后续阶段使用的方案与朗诵提示。
任务包由机器人模块装配，只包含 `audio.wav`、`job.json`、`job.schema.json`、`remote.py`、`wire.py`。
远端执行器只依赖机器人已有 ROS 环境和标准库，不依赖本机业务模块；运行时资源通过包资源定位。

表演 ID、音频尝试 ID、下发执行 ID 分开管理。再次下发复制已准备任务包，更新执行身份与播放参数，源产物不覆盖。
`PerformanceStore` 集中管理任务记录和 attempts 路径；HTTP 通过表演服务读取音频，不自行拼接产物路径。
结果未知时保留报告，不自动重播。`patches/` 是独立运维工具，不参与应用启动或业务流程。

## 使用与运行数据

- [使用指南](docs/usage.md)：模型设置、三步操作、音频约束、本地保存。
- [机器人执行与调试](docs/robot.md)：CLI、配置、时间轴、ROS 链路、执行状态和报告。
- [头部补丁说明](patches/README.md)：运维应用及回滚流程。
- [独立执行示例](examples/README.md)：不调用文本或语音模型，使用已有音频。

每个网页任务保存在 `.robot-poet/performances/<任务ID>/`，包括 `performance.json`、`tts-prompt.txt`、
`attempts/<请求ID>/` 下保存每次合成的音频与任务包，以及每次下发的任务包、执行报告；历史文件不覆盖。旧任务的音频仍可继续使用。
刷新恢复当前状态，不会自动进入下一步；同一请求不重复合成或重播，结果未知也不自动重试。完成后可主动重新生成音频或再次下发，复用已有方案；每次点击使用独立执行 ID。

Windows 模型设置以 DPAPI 加密保存在 `%LOCALAPPDATA%\PoetryDesk\settings.bin`；
Linux／WSL 保存在 `~/.config/poetrydesk/settings.json`（支持 `XDG_CONFIG_HOME`），使用仅当前用户可读写的权限。

## 开发与验证

```bash
python -m pip install -e ".[dev]"
python -m unittest discover -s tests -v
python -m ruff check .
python -m ruff format --check .
```

测试不访问收费接口、不连接机器人、不驱动舵机，覆盖候选方案校验与选择、三阶段复用、取消、重复请求保护、停顿裁剪、真实音频准备、独立任务包校验、执行异常和网页路由。

机器人脚本独立校验在 Linux 上运行，Windows 跳过相应检查。离线测试不代表实机动作验收。

## 当前边界

单次音频最多 120 秒，每句朗诵至少 3 秒，最多 40 句；TTS 提示词最多 3000 字符。机器人播放 24 kHz、单声道、16 位 PCM WAV。
时间轴依据真实停顿生成，强配乐、连读或漏读可能影响诗句对应；找不到足够停顿时明确停止。
只填题目时请核对模型提供的原文、作者和朝代，或直接粘贴已核验原文。
