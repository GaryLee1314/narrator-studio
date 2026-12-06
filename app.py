"""AI 视频自动解说商用工作台 FastAPI 服务端。"""
import asyncio
import hmac
import json
import os
import shutil
import traceback
import uuid
from pathlib import Path
from typing import Any

import edge_tts
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from engine.audio_sync import VOICE_CATALOG, compose_final_video, render_aligned_narration
from engine.gemini_client import STYLE_CATALOG, generate_storyboard
from engine.video_utils import create_thumbnail, cut_clip, detect_highlight, extract_frames, probe_video

BASE_DIR = Path(__file__).resolve().parent
JOBS_DIR = BASE_DIR / "jobs"
PREVIEW_DIR = JOBS_DIR / "_previews"
STATIC_DIR = BASE_DIR / "static"

JOBS_DIR.mkdir(parents=True, exist_ok=True)
PREVIEW_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Milo AI 视频解说工作台", version="2.0.0")

# 内存任务状态表（记录各后台任务的进度、步骤提示和结果）
TASKS: dict[str, dict[str, Any]] = {}

# 公网访问安全配置（不设 STUDIO_ACCESS_TOKEN 时本地免密；挂 Cloudflare 公网时建议设置）
MAX_UPLOAD_MB = max(10, int(os.environ.get("STUDIO_MAX_UPLOAD_MB", "250")))
ALLOW_SERVER_KEY = os.environ.get("STUDIO_ALLOW_SERVER_KEY", "").strip().lower() in ("1", "true", "yes")
PIPELINE_SEM = asyncio.Semaphore(2)


def _get_access_token() -> str:
    return os.environ.get("STUDIO_ACCESS_TOKEN", "").strip()


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """若配置了 STUDIO_ACCESS_TOKEN，则对 /api/*（除 /api/config）强制校验口令。"""
    expected = _get_access_token()
    path = request.url.path
    if expected and path.startswith("/api/") and path != "/api/config":
        provided = (
            request.headers.get("x-studio-token")
            or request.query_params.get("token")
            or ""
        ).strip()
        if not hmac.compare_digest(provided, expected):
            return JSONResponse(status_code=401, content={"detail": "访问口令无效或未输入"})
    return await call_next(request)


class SegmentItem(BaseModel):
    start: float
    end: float
    text: str


class AnalyzeRequest(BaseModel):
    job_id: str
    mode: str = Field(default="full", pattern="^(full|highlight)$")
    style_id: str = "general"
    custom_prompt: str = ""
    api_key: str = ""
    model: str = "gemini-2.5-flash"


class RenderRequest(BaseModel):
    job_id: str
    segments: list[SegmentItem]
    voice: str = "zh-CN-YunxiNeural"
    rate_pct: int = Field(default=10, ge=-30, le=50)
    bgm_volume: float = Field(default=0.18, ge=0.0, le=1.0)
    burn_subtitles: bool = True


class OneClickRequest(BaseModel):
    job_id: str
    mode: str = Field(default="full", pattern="^(full|highlight)$")
    style_id: str = "general"
    custom_prompt: str = ""
    voice: str = "zh-CN-YunxiNeural"
    rate_pct: int = Field(default=10, ge=-30, le=50)
    bgm_volume: float = Field(default=0.18, ge=0.0, le=1.0)
    burn_subtitles: bool = True
    api_key: str = ""
    model: str = "gemini-2.5-flash"


class VoicePreviewRequest(BaseModel):
    voice: str = "zh-CN-YunxiNeural"
    rate_pct: int = Field(default=10, ge=-30, le=50)


class UploadInitRequest(BaseModel):
    filename: str
    size: int = Field(ge=1)


class UploadCompleteRequest(BaseModel):
    job_id: str
    filename: str
    total_chunks: int = Field(ge=1)


def _job_dir(job_id: str) -> Path:
    """校验并获取合法的任务工作目录。"""
    if not job_id.isalnum():
        raise HTTPException(status_code=400, detail="非法的任务 ID")
    d = JOBS_DIR / job_id
    if not d.exists():
        raise HTTPException(status_code=404, detail="找不到对应视频任务，请重新上传")
    return d


def _load_meta(job_dir: Path) -> dict:
    meta_path = job_dir / "meta.json"
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="任务元数据丢失")
    return json.loads(meta_path.read_text(encoding="utf-8"))


def _save_meta(job_dir: Path, meta: dict) -> None:
    (job_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _set_task(task_id: str, status: str, progress: int, stage: str, result: Any = None, error: str = "") -> None:
    TASKS[task_id] = {
        "task_id": task_id,
        "status": status,
        "progress": progress,
        "stage": stage,
        "result": result,
        "error": error,
    }


@app.get("/", response_class=HTMLResponse)
async def index():
    """返回前端工作台单页应用。"""
    html_file = STATIC_DIR / "index.html"
    return HTMLResponse(
        content=html_file.read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/config")
async def get_config():
    """返回可用音色、解说风格与环境变量密钥状态。"""
    has_srv_key = bool(ALLOW_SERVER_KEY and os.environ.get("GEMINI_API_KEY", "").strip())
    return {
        "voices": VOICE_CATALOG,
        "styles": STYLE_CATALOG,
        "has_env_key": has_srv_key,
        "default_model": os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
        "auth_required": bool(_get_access_token()),
        "max_upload_mb": MAX_UPLOAD_MB,
    }


@app.get("/api/auth/check")
async def check_auth():
    """校验当前请求携带的访问口令是否有效。"""
    return {"ok": True}


ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}


def _validate_ext(orig_name: str) -> str:
    ext = Path(orig_name).suffix.lower() or ".mp4"
    if ext not in ALLOWED_VIDEO_EXTS:
        raise HTTPException(status_code=400, detail=f"暂不支持该视频格式：{ext}")
    return ext


async def _finalize_uploaded_video(job_id: str, job_dir: Path, orig_name: str, src_path: Path) -> dict:
    """探测视频元数据、生成缩略图并保存任务初始信息。"""
    try:
        info = await asyncio.to_thread(probe_video, str(src_path))
        thumb_path = job_dir / "thumb.jpg"
        await asyncio.to_thread(create_thumbnail, str(src_path), str(thumb_path), info["duration"])
    except Exception as e:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"视频解析失败：{e}")

    meta = {
        "job_id": job_id,
        "orig_name": orig_name,
        "src_file": src_path.name,
        "info": info,
    }
    _save_meta(job_dir, meta)
    return {
        "job_id": job_id,
        "orig_name": orig_name,
        "info": info,
        "source_url": f"/api/jobs/{job_id}/file/{src_path.name}",
        "thumb_url": f"/api/jobs/{job_id}/file/thumb.jpg",
    }


@app.post("/api/upload")
async def upload_video(file: UploadFile = File(...)):
    """接收上传的任意视频文件并解析其基础属性（适合小文件直传）。"""
    orig_name = file.filename or "video.mp4"
    ext = _validate_ext(orig_name)

    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    src_path = job_dir / f"source{ext}"

    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    written = 0
    try:
        with src_path.open("wb") as f:
            while chunk := await file.read(1024 * 1024):
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(status_code=413, detail=f"文件超过限制（最大 {MAX_UPLOAD_MB} MB）")
                f.write(chunk)
    except HTTPException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise

    return await _finalize_uploaded_video(job_id, job_dir, orig_name, src_path)


@app.post("/api/upload/init")
async def upload_init(req: UploadInitRequest):
    """初始化分片上传任务（用于突破 Cloudflare 100MB 单请求限制）。"""
    _validate_ext(req.filename)
    if req.size > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"文件超过限制（最大 {MAX_UPLOAD_MB} MB）")
    job_id = uuid.uuid4().hex[:12]
    job_dir = JOBS_DIR / job_id
    (job_dir / "chunks").mkdir(parents=True, exist_ok=True)
    return {"job_id": job_id}


@app.post("/api/upload/chunk")
async def upload_chunk(
    job_id: str = Query(...),
    index: int = Query(..., ge=0),
    chunk: UploadFile = File(...),
):
    """接收单个分片数据块。"""
    job_dir = _job_dir(job_id)
    chunks_dir = job_dir / "chunks"
    chunks_dir.mkdir(exist_ok=True)
    part_path = chunks_dir / f"{index:05d}.part"
    with part_path.open("wb") as f:
        while buf := await chunk.read(1024 * 1024):
            f.write(buf)
    return {"ok": True, "index": index}


@app.post("/api/upload/complete")
async def upload_complete(req: UploadCompleteRequest):
    """合并全部分片并完成视频解析。"""
    job_dir = _job_dir(req.job_id)
    ext = _validate_ext(req.filename)
    chunks_dir = job_dir / "chunks"
    src_path = job_dir / f"source{ext}"

    try:
        with src_path.open("wb") as out_f:
            for idx in range(req.total_chunks):
                part = chunks_dir / f"{idx:05d}.part"
                if not part.exists():
                    raise HTTPException(status_code=400, detail=f"缺少分片 #{idx}")
                with part.open("rb") as in_f:
                    shutil.copyfileobj(in_f, out_f)
        shutil.rmtree(chunks_dir, ignore_errors=True)
    except HTTPException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise

    return await _finalize_uploaded_video(req.job_id, job_dir, req.filename, src_path)


@app.post("/api/voice-preview")
async def voice_preview(req: VoicePreviewRequest):
    """生成并返回选定音色的试听音频 URL。"""
    safe_voice = "".join(ch for ch in req.voice if ch.isalnum() or ch in "-_")
    fname = f"{safe_voice}_{req.rate_pct:+d}.mp3"
    out_path = PREVIEW_DIR / fname
    if not out_path.exists():
        sample_text = "欢迎使用 AI 智能视频解说工作台，现在为您试听当前配音音色效果。"
        comm = edge_tts.Communicate(text=sample_text, voice=req.voice, rate=f"{req.rate_pct:+d}%")
        await comm.save(str(out_path))
    return {"audio_url": f"/api/previews/{fname}"}


@app.get("/api/previews/{fname}")
async def get_preview_audio(fname: str):
    path = (PREVIEW_DIR / fname).resolve()
    if path.parent != PREVIEW_DIR.resolve() or not path.exists():
        raise HTTPException(status_code=404, detail="试听音频不存在")
    return FileResponse(path, media_type="audio/mpeg")


async def _run_analyze_pipeline(task_id: str, req: AnalyzeRequest, update_progress_base: int = 0, span: int = 100) -> dict:
    """执行视频模式选段、关键帧提取与 Gemini 分镜台词生成。"""
    job_dir = _job_dir(req.job_id)
    meta = _load_meta(job_dir)
    src_path = job_dir / meta["src_file"]
    info = meta["info"]
    duration = info["duration"]

    def pct(frac: float) -> int:
        return min(99, update_progress_base + int(span * frac))

    _set_task(task_id, "running", pct(0.1), "正在分析视频动态分布与选段...")
    is_static = False
    start, end = 0.0, duration

    if req.mode == "highlight":
        hl = await asyncio.to_thread(detect_highlight, str(src_path), duration)
        start, end = hl["start"], hl["end"]
        is_static = hl["is_static"]
        work_clip = job_dir / "work_clip.mp4"
        _set_task(task_id, "running", pct(0.3), f"正在截取高能片段 ({start:.1f}s - {end:.1f}s)...")
        await asyncio.to_thread(cut_clip, str(src_path), str(work_clip), start, end)
    else:
        # 整片模式也采样判断下偏动还是偏静，若源文件非 MP4 则转码为统一 work_clip.mp4
        hl = await asyncio.to_thread(detect_highlight, str(src_path), min(duration, 30.0))
        is_static = hl["is_static"]
        if src_path.suffix.lower() != ".mp4":
            work_clip = job_dir / "work_clip.mp4"
            _set_task(task_id, "running", pct(0.3), "正在标准化视频格式...")
            await asyncio.to_thread(cut_clip, str(src_path), str(work_clip), 0.0, duration)
        else:
            work_clip = src_path

    clip_info = await asyncio.to_thread(probe_video, str(work_clip))
    clip_duration = clip_info["duration"]

    _set_task(task_id, "running", pct(0.5), "正在按时间轴均匀提取高清关键帧...")
    frames_dir = job_dir / "frames"
    shutil.rmtree(frames_dir, ignore_errors=True)
    # 按视频总长动态分配抽帧数：短片 4-16 张，长视频最多 48 张供分窗调用
    target_frames = min(48, max(12, int(round(clip_duration / 3.0))))
    frames = await asyncio.to_thread(extract_frames, str(work_clip), str(frames_dir), 0.0, clip_duration, target_frames)

    _set_task(task_id, "running", pct(0.75), "正在调用 Gemini 生成时间轴分镜解说词...")
    storyboard = await asyncio.to_thread(
        generate_storyboard,
        frames,
        clip_duration,
        req.style_id,
        req.custom_prompt,
        is_static,
        req.api_key,
        req.model,
        ALLOW_SERVER_KEY,
    )

    meta["work_clip"] = work_clip.name
    meta["clip_info"] = clip_info
    meta["mode"] = req.mode
    meta["range"] = {"start": start, "end": end}
    meta["is_static"] = is_static
    meta["storyboard"] = storyboard
    meta["frames"] = [
        {"time": f["time"], "url": f"/api/jobs/{req.job_id}/file/frames/{f['name']}"}
        for f in frames
    ]
    _save_meta(job_dir, meta)

    return {
        "job_id": req.job_id,
        "mode": req.mode,
        "range": meta["range"],
        "clip_duration": clip_duration,
        "is_static": is_static,
        "work_clip_url": f"/api/jobs/{req.job_id}/file/{work_clip.name}",
        "frames": meta["frames"],
        "storyboard": storyboard,
    }


async def _run_render_pipeline(
    task_id: str,
    job_id: str,
    segments: list[dict],
    voice: str,
    rate_pct: int,
    bgm_volume: float,
    burn_subtitles: bool,
    update_progress_base: int = 0,
    span: int = 100,
) -> dict:
    """执行分段配音、音画严格对齐、混音与字幕烧录成片。"""
    job_dir = _job_dir(job_id)
    meta = _load_meta(job_dir)
    work_clip = job_dir / meta.get("work_clip", meta["src_file"])
    clip_info = meta.get("clip_info") or meta["info"]
    clip_duration = clip_info["duration"]

    def pct(frac: float) -> int:
        return min(99, update_progress_base + int(span * frac))

    _set_task(task_id, "running", pct(0.2), "正在分段合成配音并校准时间轴...")
    tts_res = await render_aligned_narration(
        segments=segments,
        clip_duration=clip_duration,
        job_dir=str(job_dir),
        voice=voice,
        rate_pct=rate_pct,
    )

    _set_task(task_id, "running", pct(0.7), "正在进行原声混音与字幕压制合成...")
    final_mp4 = job_dir / "final.mp4"
    await asyncio.to_thread(
        compose_final_video,
        str(work_clip),
        tts_res["narration_mp3"],
        tts_res["srt_path"],
        str(final_mp4),
        clip_duration,
        clip_info["has_audio"],
        bgm_volume,
        burn_subtitles,
        clip_info["height"],
        clip_info.get("codec_name", "h264"),
    )

    final_info = await asyncio.to_thread(probe_video, str(final_mp4))
    meta["last_render"] = {
        "voice": voice,
        "rate_pct": rate_pct,
        "bgm_volume": bgm_volume,
        "burn_subtitles": burn_subtitles,
        "warnings": tts_res["warnings"],
        "final_duration": final_info["duration"],
    }
    if "storyboard" in meta:
        meta["storyboard"]["segments"] = segments
    _save_meta(job_dir, meta)

    ts_bust = uuid.uuid4().hex[:6]
    return {
        "job_id": job_id,
        "final_url": f"/api/jobs/{job_id}/file/final.mp4?v={ts_bust}",
        "audio_url": f"/api/jobs/{job_id}/file/narration.mp3?v={ts_bust}",
        "srt_url": f"/api/jobs/{job_id}/file/subtitles.srt?v={ts_bust}",
        "final_duration": final_info["duration"],
        "clip_duration": clip_duration,
        "warnings": tts_res["warnings"],
        "aligned": [
            {
                "index": a["index"],
                "actual_start": a["actual_start"],
                "actual_end": a["actual_end"],
                "raw_dur": a["raw_dur"],
                "aligned_dur": a["aligned_dur"],
                "trimmed": a["trimmed"],
            }
            for a in tts_res["aligned"]
        ],
    }


@app.post("/api/analyze")
async def start_analyze(req: AnalyzeRequest):
    """启动异步分镜台词生成任务。"""
    _job_dir(req.job_id)
    task_id = uuid.uuid4().hex[:12]
    _set_task(task_id, "running", 2, "准备分析视频...")

    async def runner():
        try:
            _set_task(task_id, "running", 3, "等待处理队列...")
            async with PIPELINE_SEM:
                res = await _run_analyze_pipeline(task_id, req)
            _set_task(task_id, "done", 100, "分镜解说脚本已生成", result=res)
        except Exception as e:
            traceback.print_exc()
            _set_task(task_id, "error", 0, "分析失败", error=str(e))

    asyncio.create_task(runner())
    return {"task_id": task_id}


@app.post("/api/render")
async def start_render(req: RenderRequest):
    """基于当前可编辑的分镜台词重新配音合成成片。"""
    _job_dir(req.job_id)
    task_id = uuid.uuid4().hex[:12]
    _set_task(task_id, "running", 5, "准备配音合成...")

    async def runner():
        try:
            _set_task(task_id, "running", 5, "等待处理队列...")
            segs = [s.model_dump() for s in req.segments]
            async with PIPELINE_SEM:
                res = await _run_render_pipeline(
                    task_id,
                    req.job_id,
                    segs,
                    req.voice,
                    req.rate_pct,
                    req.bgm_volume,
                    req.burn_subtitles,
                )
            _set_task(task_id, "done", 100, "成片合成完成", result=res)
        except Exception as e:
            traceback.print_exc()
            _set_task(task_id, "error", 0, "合成失败", error=str(e))

    asyncio.create_task(runner())
    return {"task_id": task_id}


@app.post("/api/oneclick")
async def start_oneclick(req: OneClickRequest):
    """一键全自动执行：分析生成分镜 + 配音对齐 + 字幕烧录合成。"""
    _job_dir(req.job_id)
    task_id = uuid.uuid4().hex[:12]
    _set_task(task_id, "running", 2, "启动一键全自动解说流水线...")

    async def runner():
        try:
            _set_task(task_id, "running", 3, "等待处理队列...")
            analyze_req = AnalyzeRequest(
                job_id=req.job_id,
                mode=req.mode,
                style_id=req.style_id,
                custom_prompt=req.custom_prompt,
                api_key=req.api_key,
                model=req.model,
            )
            async with PIPELINE_SEM:
                analyze_res = await _run_analyze_pipeline(task_id, analyze_req, update_progress_base=0, span=55)
                render_res = await _run_render_pipeline(
                    task_id,
                    req.job_id,
                    analyze_res["storyboard"]["segments"],
                    req.voice,
                    req.rate_pct,
                    req.bgm_volume,
                    req.burn_subtitles,
                    update_progress_base=55,
                    span=45,
                )
            _set_task(
                task_id,
                "done",
                100,
                "一键出片完成",
                result={"analyze": analyze_res, "render": render_res},
            )
        except Exception as e:
            traceback.print_exc()
            _set_task(task_id, "error", 0, "处理失败", error=str(e))

    asyncio.create_task(runner())
    return {"task_id": task_id}


@app.get("/api/tasks/{task_id}")
async def get_task_status(task_id: str):
    """轮询查询后台任务状态。"""
    task = TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


@app.get("/api/jobs")
async def list_jobs():
    """列出历史视频处理任务，便于刷新恢复或清理空间。"""
    items = []
    for d in JOBS_DIR.iterdir():
        if not d.is_dir() or d.name.startswith("_") or not d.name.isalnum():
            continue
        meta_file = d / "meta.json"
        if not meta_file.exists():
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        total_bytes = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        has_final = (d / "final.mp4").exists()
        items.append({
            "job_id": d.name,
            "orig_name": meta.get("orig_name", d.name),
            "title": (meta.get("storyboard") or {}).get("title", ""),
            "duration": (meta.get("info") or {}).get("duration", 0.0),
            "has_final": has_final,
            "size_mb": round(total_bytes / (1024 * 1024), 1),
            "mtime": meta_file.stat().st_mtime,
            "thumb_url": f"/api/jobs/{d.name}/file/thumb.jpg" if (d / "thumb.jpg").exists() else "",
        })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"jobs": items[:20]}


@app.get("/api/jobs/{job_id}")
async def get_job_detail(job_id: str):
    """恢复单个历史任务的完整上下文与已生成产物。"""
    job_dir = _job_dir(job_id)
    meta = _load_meta(job_dir)
    work_clip_name = meta.get("work_clip", meta["src_file"])
    has_final = (job_dir / "final.mp4").exists()
    ts_bust = uuid.uuid4().hex[:6]
    return {
        "job_id": job_id,
        "orig_name": meta.get("orig_name", ""),
        "info": meta.get("info"),
        "clip_info": meta.get("clip_info") or meta.get("info"),
        "mode": meta.get("mode", "full"),
        "range": meta.get("range"),
        "is_static": meta.get("is_static", False),
        "source_url": f"/api/jobs/{job_id}/file/{meta['src_file']}",
        "work_clip_url": f"/api/jobs/{job_id}/file/{work_clip_name}",
        "frames": meta.get("frames", []),
        "storyboard": meta.get("storyboard"),
        "last_render": meta.get("last_render"),
        "has_final": has_final,
        "final_url": f"/api/jobs/{job_id}/file/final.mp4?v={ts_bust}" if has_final else "",
        "audio_url": f"/api/jobs/{job_id}/file/narration.mp3?v={ts_bust}" if (job_dir / "narration.mp3").exists() else "",
        "srt_url": f"/api/jobs/{job_id}/file/subtitles.srt?v={ts_bust}" if (job_dir / "subtitles.srt").exists() else "",
    }


@app.delete("/api/jobs/{job_id}")
async def delete_job(job_id: str):
    """删除指定任务目录释放磁盘空间。"""
    job_dir = _job_dir(job_id)
    shutil.rmtree(job_dir, ignore_errors=True)
    return {"ok": True, "deleted": job_id}


@app.get("/api/jobs/{job_id}/file/{subpath:path}")
async def serve_job_file(job_id: str, subpath: str, download: int = Query(default=0)):
    """安全提供工作目录内视频、音频、关键帧、字幕的预览或下载。"""
    job_dir = _job_dir(job_id).resolve()
    target = (job_dir / subpath).resolve()
    if job_dir not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    filename = target.name if download else None
    return FileResponse(target, filename=filename)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8765, reload=False)
