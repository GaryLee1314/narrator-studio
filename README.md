# Narrator Studio · AI 智能视频解说工作台

上传任意横屏、竖屏、动态或静止视频，自动识别画面并生成时间轴分镜解说词、音画严格对齐的中文配音、原声混音及同步硬字幕。

## 核心特性

- **任意视频兼容**：支持 `MP4 / MOV / MKV / WebM / AVI`；提供「整片完整解说」与「高能片段精剪」双模式，**纯静止或微动视频自动兜底不报错**。
- **结构化时间轴分镜**：调用 `Gemini 2.5 Flash` 原生 JSON Schema 输出带精确起止时间戳的分镜台词，内置 **7 种解说风格**（通用质感、爆款短视频、体育激情、温暖治愈、纪录片科普、一本正经吐槽、自定义）。
- **商用级音画严格对齐**：支持 4 路并发调用 `edge-tts` 并按句哈希缓存（改词重配无需重复请求）；超出窗口时优先原生语速重配，再通过 `FFmpeg atempo + adelay + amix + alimiter` 严丝合缝锁定成片总时长。
- **GPU 硬件加速与混音烧录**：自动探测 `NVENC / QSV / AMF` 硬件加速压制（不兼容时自动降级 `libx264`）；支持保留原声做 `sidechaincompress` 自动闪避混音，并自动生成及烧录同步中文字幕。
- **在线台词编辑与秒级重合成**：支持在网页端试听 6 种中文广播级音色，直接增删改分镜台词后无需重调大模型，2–4 秒即可重新合成成片。

## 技术栈

- **工程与运行**：Python 3.12+、`uv`、`FFmpeg / FFprobe`
- **后端服务**：FastAPI、Uvicorn、Pydantic、`asyncio`
- **视觉与多模态**：OpenCV、NumPy、Gemini REST API（Structured Outputs）
- **配音与前端**：`edge-tts`、原生 HTML5 + CSS3 + Vanilla JS（零 Node.js 构建依赖）

## 快速开始

### 1. 前置准备
1. 安装 **Python 3.11+** 与 **`uv`**（[安装说明](https://docs.astral.sh/uv/)）。
2. 安装 **FFmpeg** 并加入系统 `PATH`（Windows 可运行 `winget install Gyan.FFmpeg` 后重开终端）。
3. 前往 [Google AI Studio](https://aistudio.google.com/apikey) 申请免费的 `GEMINI_API_KEY`，写入环境变量：
   ```powershell
   $env:GEMINI_API_KEY="你的API_Key"
   ```

### 2. 安装依赖并启动

```powershell
git clone https://github.com/GaryLee1314/narrator-studio.git
cd narrator-studio
uv sync
uv run uvicorn app:app --host 127.0.0.1 --port 8765
```

或者在 Windows 下直接运行一键启动脚本：

```powershell
.\start_studio.ps1
```

启动后在浏览器访问 `http://127.0.0.1:8765` 即可使用。

## 公网部署（0 元 + Cloudflare Tunnel 绑自己域名）

如果希望在电脑开机时通过自己的域名在手机或外部访问：

1. 安装 Cloudflare 客户端：`winget install --id Cloudflare.cloudflared -e`
2. 一键开启保护口令 + 穿透：
   ```powershell
   .\start_tunnel.ps1
   ```
   - 设置 `STUDIO_ACCESS_TOKEN` 环境变量后，网页会自动弹出访问口令校验框，防止他人盗刷 `GEMINI_API_KEY`。
   - 设置 `CF_TUNNEL_TOKEN` 环境变量后（在 Cloudflare Zero Trust 控制台创建 Tunnel 获取），运行 `.\start_tunnel.ps1` 即可直接绑定到你的固定域名；未设置时则默认生成临时 `trycloudflare.com` 体验链接。

## 目录结构

```text
narrator-studio/
├── app.py                  # FastAPI 服务与异步任务调度
├── engine/
│   ├── video_utils.py      # 视频规格探测、动静选段/静止兜底、抽帧与切片
│   ├── gemini_client.py    # 多模态关键帧请求、JSON Schema 分镜与退避重试
│   └── audio_sync.py       # 分段配音、atempo 对齐、混音与 SRT 字幕烧录
├── static/
│   ├── index.html          # 深色剪辑工作台页面结构
│   ├── style.css           # 样式表
│   └── app.js              # 交互、分片上传与分镜时间轴编辑器
├── pyproject.toml          # uv 项目依赖定义
├── uv.lock                 # 依赖版本锁文件
└── start_studio.ps1        # Windows 一键启动脚本
```
