# 随堂记 · 本地实时学习文档

把电脑正在播放的网课、讲解视频或线上会议的声音，实时变成字幕，并边听边整理成能复习的学习文档。**语音识别、整理、存储全部在这台 Windows 电脑上完成**，运行时不调用云端服务。

![实时工作台](artifacts/screenshots/live.png)

本机已安装完成并下载好模型。直接双击 [`start.cmd`](start.cmd) 即可使用，浏览器会自动打开 `http://127.0.0.1:8765`（如果端口被占用，程序会选下一个空闲端口，以窗口里打印的地址为准）。

首次打开时，它会先加载语音模型、再加载整理模型；状态面板里的三项变为“就绪”后即可开始。8 GB 显存的 RTX 4060 Laptop 上实测整个加载过程约 15–25 秒。

> 画面不参与识别：这个原型只记录声音，不截屏、不 OCR 课件，也不会上传原视频。它把重点放在“实时字幕 + 滚动学案 + 定稿导出”这条主链路上。

## 三种用法

### 1. 正在播放的视频（系统声音，最通用）

本地播放器、浏览器网课、直播、线上会议都可以。

1. 在首页选择 **正在播放的视频**，选择输出设备（默认会选当前播放设备）。
2. 填一个课程名称；术语/主题提示可选，但很有用（例如“凸函数、步长、学习率”）。
3. 点击 **开始实时记录**，再切换到视频窗口开始播放。
4. 只有听到第一段声音才启动时间轴，因此切窗口的时间不会被算进视频时间。
5. 想结束时回到随堂记，点击 **结束并定稿**。实时草稿会被整理为完整学案，可下载 Markdown 或可打印 HTML（浏览器里可再“打印 → 另存为 PDF”）。

它录的是所选播放设备的系统声音回环（WASAPI Loopback），不是麦克风。用耳机或外放都可以；但在录制期间，同一个播放设备的其他声音（消息提示、音乐等）也会被录进去。

### 2. 本地视频或音频文件

切到 **本地文件**，拖入或选择文件即可。它会把文件按原速解码，边“回放”边出字幕和笔记，不需要系统声卡。

- 支持 MP4、MKV、WebM、MP3、WAV 等 PyAV/FFmpeg 能解码的音视频格式。
- 原文件只在本机读取；处理完成后会自动删除上传的临时副本。
- 单文件上限默认 4 GB，可在启动前用 `STUDY_MAX_UPLOAD_MB` 调整。
- 视频播完后会自动进入定稿；中途也可以在页面里结束。

### 3. 没有现成视频？一键体验

点 **先用示例音频体验**。示例是一段 95 秒的中文讲解（Windows 本机语音合成），完整走一遍“字幕 → 滚动笔记 → 定稿 → 导出”的过程，不需要任何外部素材。

## 实时与定稿分别是什么

| 阶段 | 行为 | 大致延迟 |
| --- | --- | --- |
| 实时字幕 | 声音分句后马上转写，显示当前未定稿的临时字幕（浅绿色行） | GPU 上通常 2–5 秒 |
| 滚动学案 | 每积累约一个主题量的新文字（约 18 秒以上）调用一次本机 Qwen，**增量**更新概览、小节、要点、术语和自测题 | 字幕后再慢约 3–8 秒 |
| 定稿 | 点结束（或文件播完）后，先收尾转写，再用**完整逐字稿**重新整理一份 2–6 节的学案，并生成自测题、易错点、待核对项 | 约 10–25 秒 |

定稿的每个小节时间范围不是模型“数秒”猜出来的：服务器会用逐字稿做中日韩 n-gram 对齐，把每个定稿小节对应回真实的逐字稿时间段（见 [`study/notes.py`](study/notes.py) 的 `align_section_timestamps`）。如果模型漏掉了后半段内容，时间轴会留出缺口并提示“部分逐字稿未能归入分节笔记”。

## 它是怎么在本机跑起来的

```text
播放器的系统声音 ──WASAPI 回环──┐
本地视频/音频文件 ──PyAV 解码────┴─→ 16 kHz 单声道
                                          │
                         能量门控分句 + Silero VAD
                                          │
                        faster-whisper large-v3-turbo（CUDA）
                                          │
                           实时字幕（带时间戳的逐字稿）
                                          │
              Qwen3-4B-Instruct-2507（llama.cpp，全部本机）
                                          │
                     增量滚动学案 → 定稿 → Markdown / HTML / PDF
```

实现要点：

- **音频**：`pyaudiowpatch` 打开 WASAPI Loopback；回调线程只负责拷贝，重采样到 16 kHz 单声道；20 ms 帧做能量门控与端点切分。无声时不会调用 Whisper。
- **语音识别**：`faster-whisper==1.2.1` + `large-v3-turbo` CTranslate2 模型，RTX 4060 上使用 `int8_float16`。每次最多送入 12 秒的语音片段；预览和正式输出共用一个串行 worker，避免并发抢显存。
- **整理模型**：Qwen3-4B-Instruct-2507 的 Q4_K_M GGUF，由 `llama.cpp` 的本地 `llama-server` 提供 OpenAI 兼容接口。启动参数为单 slot、8192 上下文、量化 KV 缓存，与 Whisper 同时加载时在本机 8 GB 显存上占用约 6.9 GB。
- **增量笔记**：每次只把新增逐字稿交给模型，服务器维护已有小节标题并合并重复要点；模型只写文字，时间戳永远由服务器和真实逐字稿生成。
- **定稿**：当完整逐字稿能放进一次 8K 上下文时，定稿只依据完整逐字稿（避免模型被早期草稿内容不足影响）；超长课程会退回使用实时草稿，并提示限制（见下文）。
- **本地保护**：服务只监听 `127.0.0.1`；每次启动生成一个随机 API 令牌并写入首页，写操作都需要令牌，防止其他网页在后台调用本机接口。原始音频不进日志，导出文件由本机直接下载。

## 目录

| 路径 | 说明 |
| --- | --- |
| `run.py` / `start.cmd` | 启动器（自动选端口、加载模型、打开浏览器） |
| `study/` | 后端：音频、流式转写、增量笔记、模型进程管理、导出、FastAPI 路由 |
| `static/` | 单页前端（原生 HTML/CSS/JS，无构建步骤、无外网资源） |
| `scripts/setup_assets.py` | 一次性下载 Whisper、Qwen GGUF、llama.cpp、CUDA 运行库 |
| `scripts/e2e_demo.py` | 不需要浏览器的端到端接口测试 |
| `scripts/capture_ui.mjs` | 用本机 Edge（无界面）通过 CDP 点示例按钮、截图、检查布局 |
| `scripts/make_demo.ps1` | 重新生成 Windows 语音合成的 95 秒示例音频 |
| `models/` | 本地模型（约 3.84 GB） |
| `vendor/llama.cpp/` | llama-server 与 CUDA 后端 |
| `vendor/cuda/` | 从 NVIDIA redist 解出的 cuBLAS、cuDNN、CUDA runtime DLL |
| `data/sessions/` | 每次课程的会话快照（`session.json`） |
| `data/demo/demo.wav` | 内置示例音频 |
| `artifacts/` | 本次交付验证的截图、日志和导出文档 |

> `models/`、`vendor/`、`.venv/`、`.cache/` 都在本机生成，体积较大；如果换机器，按“首次安装”重新生成即可。

## 第一次安装 / 迁移到另一台电脑

要求：Windows 10/11 64 位、Python 3.12、NVIDIA 显卡（建议至少 8 GB 显存；实测平台是 RTX 4060 Laptop 8 GB，驱动 572.83）。首次安装需要联网，建议预留 12 GB 磁盘。

```powershell
cd D:\Project\git\live-study-notes

# 1) Python 依赖（这台机器的 .venv 已经装好；下面仅用于新机器）
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2) 本地模型、llama.cpp 与 CUDA 运行库（约 5 GB 下载，全部落在项目内）
.\.venv\Scripts\python.exe scripts\setup_assets.py
```

如果 PyPI 直连不稳定，可以在 pip 命令后加 `-i https://mirrors.aliyun.com/pypi/simple`。`setup_assets.py` 默认通过 `hf-mirror.com` 下载 Hugging Face 模型，通过 `gh-proxy.com` 下载 GitHub 的 llama.cpp 二进制，通过 `developer.download.nvidia.com` 下载 CUDA 12.4/cuDNN 9 的 redist 归档。也可用参数或环境变量覆盖：

```powershell
.\.venv\Scripts\python.exe scripts\setup_assets.py --mirror https://huggingface.co --github-mirror "" --workers 4
```

- 下载完成后，脚本会核对 sha256 与文件大小；失败可直接重跑，已完成的大文件会跳过。
- 不需要安装 CUDA Toolkit 或 cuDNN 安装器：Windows 版 cuBLAS/cuDNN/cudart DLL 放在 `vendor/cuda/`，启动时动态加入进程的 DLL 搜索路径。
- 只想补某一项：`--skip-whisper`、`--skip-qwen`、`--skip-llama`、`--skip-cuda` 可组合使用。
- 如果系统里的 `127.0.0.1` 代理已经失效，脚本会主动绕过系统代理；无需先修代理。

## 配置项

环境变量可在启动前设置（PowerShell 用 `$env:NAME="value"`）：

| 变量 | 默认 | 用途 |
| --- | --- | --- |
| `STUDY_PORT` | `8765` | Web 界面端口（占用时自动换下一个） |
| `STUDY_LLM_PORT` | `8766` | 内置 llama-server 的端口（占用时会尝试复用已有 OpenAI 兼容服务） |
| `STUDY_LLM_BASE_URL` | 空 | 改用外部 OpenAI 兼容本地服务（例如 `http://127.0.0.1:11434/v1`）；仍在本机 |
| `STUDY_LLM_CONTEXT` | `8192` | 整理模型上下文；显存紧张可改为 `4096`，长课定稿会更早退回草稿 |
| `STUDY_ASR_DEVICE` / `STUDY_ASR_COMPUTE` | `cuda` / `int8_float16` | Whisper 设备与精度；CUDA 失败会自动退回 CPU（较慢） |
| `STUDY_FILE_SPEED` | `1.0` | 本地文件的回放速度（1 = 原速；调试可设 `2.0`） |
| `STUDY_NO_BROWSER` | 空 | 设为 `1` 时启动后不自动打开浏览器（测试常用） |
| `STUDY_API_TOKEN` | 随机生成 | 仅测试时固定 API 令牌用；日常不需要设置 |
| `STUDY_MAX_UPLOAD_MB` | `4096` | 本地上传文件大小上限 |
| `STUDY_DATA_DIR` | `<项目>/data` | 会话、上传、日志所在目录 |
| `STUDY_WHISPER_DIR` / `STUDY_QWEN_MODEL` | `models/` 内 | 自定义本地模型路径 |

## 测试与验证

```powershell
# 单元测试（笔记合并、定稿清洗、时间戳对齐、导出、转义、令牌模板）
.\.venv\Scripts\python.exe -m unittest discover -s tests

# 接口端到端：用示例音频走一遍转写 → 实时整理 → 定稿 → 导出（约 1–2 分钟）
$env:STUDY_API_TOKEN = "local-test"
$env:STUDY_NO_BROWSER = "1"
$env:STUDY_PORT = "8765"
Start-Process .\.venv\Scripts\python.exe -ArgumentList "run.py"
# 等 /api/meta 的 asr、llm 都变成 ready 后：
.\.venv\Scripts\python.exe scripts\e2e_demo.py --speed 2.0

# 真实浏览器 UI（需要本机 Edge；会点“示例音频体验”并截图，约 2 分钟）
node scripts\capture_ui.mjs --base http://127.0.0.1:8765
```

本次交付在这台机器上实际验证过：

- 单元测试 14 项通过。
- 真实 GPU 端到端：95 秒示例音频 → 12 段字幕 → 5 个学案小节（时间轴对齐逐字稿）→ Markdown/HTML 导出，无 error / warning。
- 通过无界面 Edge 真实点击“示例音频体验”：首页、实时页、定稿页截图与布局测量通过；1440 px 视口无横向溢出，实时工作区不超出视口；结束后能返回学习档案并看到完成记录。
- 两个模型同时常驻时显存占用约 6.9 GB / 8 GB；启动顺序先 Whisper 后 llama.cpp，避免同时加载造成峰值。

可查看 [`artifacts/screenshots/home.png`](artifacts/screenshots/home.png)、[`artifacts/screenshots/live.png`](artifacts/screenshots/live.png)、[`artifacts/screenshots/final.png`](artifacts/screenshots/final.png)，以及本次示例的定稿 [`artifacts/exports/ui-demo-study-notes.md`](artifacts/exports/ui-demo-study-notes.md) / [`artifacts/exports/ui-demo-study-notes.html`](artifacts/exports/ui-demo-study-notes.html)。

## 已知边界（原型范围）

- **只处理声音，不抓画面/课件**。公式推导、图表、代码高亮若主要靠画面表达，需要回看原视频；下一版可以加关键帧截图 + OCR，但本次没有实现。
- **语音识别会有同音字错误**（示例中“步长”偶尔被识别成“不常”、“凸函数”被识别成“突函数”）。可以在“术语或主题提示”里填关键词；正式使用前请核对逐字稿，学案里的数字、专有名词和提示也要回看视频确认。页面底部和导出文档都已标注。
- **系统回环会录到所选设备的全部声音**，录制期间尽量只播放课程声音。
- **长课**：实时滚动笔记可以一直跑；定稿在完整逐字稿放得进 8K 上下文时才使用完整逐字稿，超过后会只按实时草稿做一次汇总。很长的课程建议分成几段录制，或者提高 `STUDY_LLM_CONTEXT`（在显存允许时）。
- **单次只支持一个活跃会话**；没有麦克风模式，没有说话人分离，也没有中途暂停/续录。
- **DRM 保护的视频**可能禁止录制或截屏；本原型不绕过任何 DRM，请仅用于获得授权的个人学习内容，并遵守平台条款与版权要求。
- 只在 Windows 10/11 上验证；系统声音回环依赖 WASAPI，不适用于 macOS/Linux。界面的英文/自动语言选项已接好，但本次以中文讲解实测。
- `artifacts/` 中所有内容都来自本机测试；`.acl-recovery/` 是调试时修复 Windows 工作区权限留下的备份与恢复记录，日常使用不需要动它。

## 隐私

安装和启动后，整个使用过程都在本机完成：音频在内存中转为 PCM，语音识别在本机 GPU 上做，文字整理通过 `127.0.0.1` 的本地 llama.cpp 完成；没有遥测、外链字体、CDN 或云端 API。首次安装脚本除外，它只在安装时从上面列出的模型/软件仓库下载文件。
