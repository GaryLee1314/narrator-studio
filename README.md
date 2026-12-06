# Narrator Studio

> Local AI video commentary studio: drop in any video, get timeline-synced Gemini scripts, concurrent Chinese TTS voiceover, auto-ducked background audio, and burned-in subtitles with GPU acceleration.

本地运行的 AI 视频配音解说工作台：上传任意横竖屏、动态或静止视频，自动提取关键帧生成时间轴分镜解说、配音对齐、原声混音并烧录字幕，支持网页改词秒级重合成。

![Narrator Studio Preview](docs/preview.png)

## 核心功能

- **任意视频兼容**：支持 `MP4 / MOV / MKV / WebM / AVI`；提供「整片解说」与「高能精剪」双模式，静止或微动视频自动兜底不报错。
- **多模型时间轴分镜**：通过 `Gemini` 原生 JSON Schema 输出精确分镜脚本（支持 `gemini-2.5-flash`、`gemini-3.5-flash-lite`、`gemini-3-flash-preview`、`gemini-3.6-flash`、`gemini-2.5-pro`），内置 7 种风格并支持超过 45 秒的长视频自动分段。
- **音画严格对齐**：4 路并发调用 `edge-tts` 并按句哈希缓存；超出窗口优先使用原生语速重配，再通过 `FFmpeg atempo + adelay + amix + alimiter` 精确锁死成片总时长。
- **GPU 加速与混音烧录**：自动探测本机 `h264_nvenc` / `h264_qsv` / `h264_amf` 硬件加速（失败自动回退 `libx264`）；支持保留原声做 `sidechaincompress` 自动闪避混音，自动生成 `.srt` 并烧录中文字幕。
- **可视化剪辑台**：点击关键帧或分镜「定位」即可跳转播放画面，支持在线增删改台词、6 种音色试听、4MB 自动分片上传及历史任务恢复/清理。

## 技术栈

- **运行与环境**：Python 3.12+、`uv`、`FFmpeg / FFprobe`
- **后端服务**：FastAPI、Uvicorn、Pydantic、`asyncio`
- **视觉与大模型**：OpenCV、NumPy、Gemini REST API
- **配音与前端**：`edge-tts`、原生 HTML5 + CSS3 + Vanilla JS（无需 Node.js）

## 快速开始

### 1. 环境准备
1. 安装 **Python 3.12+** 与 **[uv](https://docs.astral.sh/uv/)**。
2. 安装 **FFmpeg** 并确保已在系统 `PATH` 中（Windows 可执行 `winget install Gyan.FFmpeg` 后重开终端）。
3. 前往 [Google AI Studio](https://aistudio.google.com/apikey) 申请免费的 `GEMINI_API_KEY`，写入环境变量：
   ```powershell
   $env:GEMINI_API_KEY="你的API_Key"
   ```

### 2. 启动工作台

```powershell
git clone https://github.com/GaryLee1314/narrator-studio.git
cd narrator-studio
uv sync
uv run uvicorn app:app --host 127.0.0.1 --port 8765
```

Windows 也可直接运行一键启动脚本（自动读取用户环境变量并打开浏览器）：

```powershell
.\start_studio.ps1
```

启动后在浏览器访问 `http://127.0.0.1:8765`。

## 目录结构

```text
narrator-studio/
├── app.py                  # FastAPI 服务、分片上传与任务队列
├── engine/
│   ├── video_utils.py      # 编码器探测、动静选段、FFmpeg 抽帧与切片
│   ├── gemini_client.py    # 多模态请求、JSON Schema 分镜与长视频分段
│   └── audio_sync.py       # 并发 TTS、哈希缓存、语速对齐、混音与字幕烧录
├── static/
│   ├── index.html          # 工作台页面结构
│   ├── style.css           # 深色界面样式
│   └── app.js              # 分片上传、播放器定位与台词编辑器
├── docs/
│   └── preview.png         # 界面预览图
├── pyproject.toml          # uv 依赖配置
├── uv.lock                 # 依赖版本锁文件
├── start_studio.ps1        # Windows 本地一键启动脚本
└── start_tunnel.ps1        # （可选）Cloudflare Tunnel 穿透启动脚本
```

<details>
<summary>可选：通过 Cloudflare Tunnel 临时或长期公开访问</summary>

1. 安装客户端：`winget install --id Cloudflare.cloudflared -e`
2. 运行 `.\start_tunnel.ps1`（建议设置环境变量 `STUDIO_ACCESS_TOKEN` 开启网页访问口令，若需绑定个人域名可设置 `CF_TUNNEL_TOKEN`）。

</details>

## 开源协议

本项目源码基于 [MIT License](LICENSE) 开源（Copyright © 2026 GaryLee1314）。调用 Gemini API、微软 `edge-tts` 等第三方在线服务时，请自行遵守对应平台的服务条款。
