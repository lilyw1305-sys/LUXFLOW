# 光序 LUXFLOW

**专业 LED 灯光编辑与控制软件**

[![Version](https://img.shields.io/badge/version-v1.0.0-brightgreen)](https://github.com/lilyw1305-sys/LUXFLOW/releases/tag/v1.0.0)
![Platform](https://img.shields.io/badge/platform-Windows-blue)
![Python](https://img.shields.io/badge/Python-3.14-blue)
![Qt](https://img.shields.io/badge/GUI-PySide6-41CD52)

光序 LUXFLOW 以**布灯、配址、灯效编排、实时桌面预览、离线节目导出**为主线，面向数字灯带和多控制器灯光工程。无需连接 AI 服务即可完成基本编辑、预览和 TF 卡导出；内置 AI 助手可通过自然语言辅助灯位布局与节目制作。

> v1.0.0 为编辑器源码首发，仅提供源码和文件格式文档，不附安装包、示例工程、个人素材、PCB 或固件。许可证由作者另行决定；当前公开源码不代表已授权再分发、修改或商用。

## 核心功能

| 工作区 | 能力 |
| --- | --- |
| 布灯图 | 毫米坐标、网格吸附、逐点、灯带条、灯带块、灯带屏、异形屏；CSV 导入、旋转、分组、施工图打印 |
| 播放器设置 | LightNodeV2 多设备配置，四路 DATA 输出容量、RGB/RGBW、色序和自动提白；地址分配、重编、接线冲突检查 |
| 效果编辑 | 多节目及分组时间轴、内置灯效、视频片段、叠加与混合、淡入淡出、逐步填充、自定义预设、联动组、撤销和重做 |
| 预览与素材 | 按灯位坐标合成效果，视频采样、多分组拼接、逐帧定位；素材重定位和工程收集 |
| AI 助手 | 自然语言编排、布灯与配址、查询已有节目、生成自定义灯效；本地校验草稿、预览、确认应用与撤销 |
| TF 导出 | 按设备分别生成无损压缩 LEDC 文件和节目清单；桌面 CRC 校验、逐帧播放，兼容旧版播放格式 |

### 软件特色

- 布灯坐标、效果分组和物理接线地址分别管理；一份效果可按多个灯组的联合坐标采样。
- 预览、程序灯效和导出共享渲染定义。自定义效果参数可保存在工程内。
- AI 可组合多步编辑，先在本机校验，再预览和应用；不会仅凭模型文本直接改写工程。
- 内置汽车底盘能量流模板由代码生成四个节目，无需原有视频素材。
- 工程与素材可收集为可移动目录，便于手工移交。源视频不随本仓库提供。

## 技术架构

```mermaid
flowchart TD
    UI["PySide6 桌面界面"] --> Layout["布灯 / 分组 / 播放器配置"]
    UI --> Timeline["节目 / 时间轴 / 素材"]
    AI["AI 助手：API 或 Codex CLI"] --> Draft["本地草稿校验与应用"]
    Draft --> Layout
    Draft --> Timeline
    Layout --> Render["NumPy 渲染与视频采样"]
    Timeline --> Render
    Render --> Preview["桌面预览"]
    Render --> Export["LEDC 编码与 CRC 校验"]
    Export --> TF["每台播放器的 TF 卡文件"]
    Layout --> Project["工程与施工图持久化"]
    Timeline --> Project
```

- **Python / PySide6 Essentials**：主窗口、布灯画布、时间轴及参数编辑；图标由程序绘制。
- **NumPy**：灯位数据、帧合成与颜色处理。
- **FFmpeg / FFprobe**：外部视频探测、解码与采样，仅视频相关功能需要。
- **AI**：Qt 网络请求或 Codex App Server 标准输入输出协议；本机执行灯位查询与结构化草稿校验。
- **文件格式**：JSON 工程、布灯图及压缩 LEDC 二进制播放文件。详见 [文件格式](FORMATS.md) 和 [LEDC 协议](LEDC_FORMAT.md)。

## 环境与安装

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows；本版以 Windows 为验证目标 |
| Python | CPython 3.14（原项目使用 3.14.5） |
| 依赖 | PySide6-Essentials 6.12.0、NumPy 2.5.5（见 requirements.txt） |
| 视频 | 可选，安装 FFmpeg 并将 ffmpeg 和 ffprobe 所在目录加入 PATH |
| AI | 可选，兼容服务 API 凭据或已安装并登录的 Codex CLI |

在 PowerShell 中执行：

```powershell
git clone https://github.com/lilyw1305-sys/LUXFLOW.git
cd LUXFLOW
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

也可以在 [Releases](https://github.com/lilyw1305-sys/LUXFLOW/releases) 下载 GitHub 自动生成的源码压缩包，解压后在根目录执行后三行。之后启动只需最后一行。打开已有工程可在应用内操作，或把工程路径作为命令行唯一参数。

## 快速入门

1. **新建工程**：启动后在「播放器设置」添加播放器；设置 DATA1–DATA4 灯数、RGB/RGBW 和色序，0 颗代表停用。
2. **布灯与配址**：进入「布灯图」，设置网格间隔（默认 5 mm），选择逐点或灯带屏等工具；分组并分配物理地址，运行接线检查。
3. **添加节目**：进入「效果编辑」，选择分组对应轨道，添加内置效果或导入自己有权使用的视频，调节颜色、速度和时间。
4. **预览**：播放或拖动时间轴检查舞台，按 S 隔离当前组，保存为 .luxproj 工程。
5. **交付**：点击「导出 TF」，选择节目并排序。导出后将对应 player-设备编号 目录内的 LEDC 文件复制到该设备 TF 卡；用节目清单核对。若未搭好真实硬件，也可在编辑器中重新打开 LEDC 检查。

不想从空白开始？使用「文件 → 从模板新建汽车底盘工程」，由内置模板生成纯电、混动、燃油、动能回收四个节目，可离线编辑和预览。

常用布灯快捷键：V 选择移动、P 逐点、L 灯带条、M 灯带屏、A 分配地址、F8 接线检查、F 适应画布、Ctrl+P 施工图。

## AI 助手

打开任一工作区右侧「AI 助手 → 设置」，选择服务，测试连接后保存。

| 接入方式 | 配置 |
| --- | --- |
| API | 通过支持 Chat Completions 的服务，配置 URL、模型及自己的 API Key。示例包含 DeepSeek、OpenAI、Gemini、Claude、Qwen、GLM、Kimi 等；以服务商实际开放模型和接口为准。 |
| Codex CLI | 安装并自行登录 Codex CLI；选择 Codex CLI 服务。可设置 CODEX_CLI_PATH 指向可执行文件。示例模型及推理强度可修改，需账户有权限。 |
| 自定义兼容服务 | 在示例 JSON 基础上添加唯一 id、name、base_url、model，远程用 HTTPS，本机可用 HTTP；免密服务可设置 requires_key:false。 |

仓库附 [ai_providers.example.json](ai_providers.example.json) 无密钥默认模板。需要自定义请复制为本地 ai_providers.json（已忽略），重启应用或在设置中点「选择 JSON…」加载，再点「重新加载」。API Key 通过界面保存于 Windows 凭据管理器，或通过 api_key_env 指定的环境变量提供，**不要写入 JSON 或 Git**。可按服务能力配置 stream、tools、json_mode、max_tokens、token_parameter 等。

尝试对助手说：

- “创建一个 8 行 16 列的灯屏，按行分成四组。”
- “选中的呼吸效果改为蓝色，速度慢一点，最后一秒淡出。”
- “做一个从左到右逐步点亮的程序效果，速度和颜色可调。”

首次发送工程摘要时需确认数据发送范围。选中「预览草稿」检查修改，满意后点「应用」；可撤销整批改动。保存、打印、导出等操作仍需在界面确认执行。模型能力、接口收费和可用性取决于服务商，离线编辑不依赖 AI。

## 硬件与通信方式

本版编辑器面向 LightNodeV2 风格的离线数字灯带播放器：

- 每台播放器 4 路（DATA1–DATA4），代码约束每路 0–512 颗灯珠。
- 支持 RGB、RGBW 及可配置字节色序；可以设置 RGBW 自动提白。
- 可在一个工程中配置多台播放器，并为每台独立导出节目。
- 数据交付通过 TF 卡上的 .ledc 文件完成。LEDC 支持原始帧、游程编码、差分、保持帧等无损编码，并包含关键帧索引和 CRC-32。
- 本仓库仅含编辑器与数据格式，**不包含硬件 PCB、设备固件、RS485/网络实时控制实现**；灯带协议发送、同步和控制由具体播放器固件实现。对接时应按 [LEDC_FORMAT.md](LEDC_FORMAT.md) 解码，并核对真实设备能力、电源、色序及接线。

## 工程结构

```text
LUXFLOW/
├── main.py                     # 入口
├── requirements.txt
├── ai_providers.example.json    # 无密钥的 AI 服务模板
├── FORMATS.md
├── LEDC_FORMAT.md
└── lux/
    ├── ui.py / ui_timeline.py   # 编辑器与时间轴
    ├── layout*.py              # 布灯编辑、布局算法与图标
    ├── hardware*.py            # 播放器和地址规则
    ├── ai_*.py                 # AI 接入、草稿和本地工具
    ├── chrome.py               # 窗口与界面组件
    ├── group_mapping.py        # 灯位分组映射
    ├── history.py / models.py  # 工程状态、历史和数据模型
    ├── render.py / procedural.py / video.py
    ├── formats.py / ledc.py / tf_playback.py
    └── chassis.py              # 程序生成的内置模板
```

## 常见问题

- **启动提示模块不存在**：确认使用新建的 .venv 解释器，并执行完整的 requirements.txt 安装。
- **视频打不开**：执行 ffmpeg -version 和 ffprobe -version 检查 PATH；重新启动终端和应用，确认素材路径存在。
- **移动工程后视频丢失**：在「素材 → 视频」重新定位；交付时使用「收集工程和素材」，复制完整收集目录。
- **导出 TF 报地址冲突或容量问题**：先检查播放器、端口容量和重复/缺失地址，核对旧工程迁移的配置。
- **AI 无法连接**：检查 API Key、模型、服务 URL、网络；Codex CLI 需已登录且该账户支持选用的模型。供应商接口变化时可换模型或调整 JSON。
- **AI 生成的草稿不适用**：重新描述需求并预览，必要时手动编辑；工程发生变化时应重新生成草稿。
- **能直接控制硬件吗？** 本版提供可视化编辑、预览和 TF 导出；实时硬件控制不在本次源码发布范围内。

## 版本更新记录

### v1.0.0

- 首次公开编辑器源码：布灯、硬件配址、节目时间轴、视频采样、程序灯效以及 TF/LEDC 导出。
- 提供 AI 助手 API / Codex CLI 接入与草稿预览、应用流程。
- 附公开格式说明及安全配置模板；不附带私人数据、测试、编译产物、安装包或素材。

## 反馈与许可

欢迎通过 [Issues](https://github.com/lilyw1305-sys/LUXFLOW/issues) 提报问题，建议附软件版本、复现步骤和已脱敏的日志。请勿提交密钥、客户资料或私人素材。

许可条款待作者确定。本次不附加任何开源许可证；请尊重作者及第三方依赖各自的权利。
