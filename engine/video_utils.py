"""视频信息探测、智能高能片段选取、抽帧与切片工具。"""
import functools
import json
import os
import subprocess
import cv2


@functools.lru_cache(maxsize=1)
def detect_h264_encoder() -> str:
    """探测本机真实可用的最快 H.264 编码器（NVIDIA/Intel/AMD 硬件优先，失败回退 libx264）。"""
    candidates = [
        ("h264_nvenc", ["-preset", "p4"]),
        ("h264_qsv", ["-preset", "veryfast"]),
        ("h264_amf", ["-quality", "speed"]),
    ]
    for enc, extra in candidates:
        cmd = [
            "ffmpeg", "-y", "-nostdin", "-v", "error",
            "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
            "-frames:v", "1", "-c:v", enc, *extra, "-f", "null", "-",
        ]
        try:
            res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=8)
            if res.returncode == 0:
                return enc
        except Exception:
            continue
    return "libx264"


def get_h264_encoder_args(force_cpu: bool = False) -> list[str]:
    """返回选定 H.264 编码器对应的 FFmpeg 高质量快速压制参数。"""
    enc = "libx264" if force_cpu else detect_h264_encoder()
    if enc == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "21", "-pix_fmt", "yuv420p"]
    if enc == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "22", "-pix_fmt", "yuv420p"]
    if enc == "h264_amf":
        return ["-c:v", "h264_amf", "-quality", "speed", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]


def probe_video(video_path: str) -> dict:
    """使用 ffprobe 获取视频的时长、分辨率、帧率及是否包含音轨。"""
    cmd = [
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        video_path,
    ]
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    info = json.loads(res.stdout)

    fmt = info.get("format", {})
    streams = info.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if v_stream is None:
        raise ValueError("未在文件中检测到有效视频流")

    # 解析帧率，如 "24000/1001" 或 "30/1"
    fps_raw = v_stream.get("r_frame_rate") or v_stream.get("avg_frame_rate") or "30/1"
    if "/" in fps_raw:
        num, den = fps_raw.split("/", 1)
        fps = float(num) / float(den) if float(den) else 30.0
    else:
        fps = float(fps_raw)

    duration = float(fmt.get("duration") or v_stream.get("duration") or 0.0)
    width = int(v_stream.get("width") or 0)
    height = int(v_stream.get("height") or 0)

    # 考虑竖屏旋转元数据，修正展示宽高
    tags = v_stream.get("tags") or {}
    side_list = v_stream.get("side_data_list") or []
    rotate = int(tags.get("rotate") or 0)
    for sd in side_list:
        if "rotation" in sd:
            rotate = int(sd["rotation"])
    if abs(rotate) in (90, 270):
        width, height = height, width

    return {
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 2),
        "has_audio": a_stream is not None,
        "codec_name": str(v_stream.get("codec_name") or "").lower(),
    }


def create_thumbnail(video_path: str, out_path: str, duration: float) -> None:
    """截取视频开头封面缩略图。"""
    t = min(0.5, max(0.0, duration * 0.1))
    cmd = [
        "ffmpeg", "-y", "-nostdin", "-v", "error",
        "-ss", f"{t:.2f}",
        "-i", video_path,
        "-frames:v", "1",
        "-vf", "scale='min(640,iw)':-2",
        out_path,
    ]
    subprocess.run(cmd, stdin=subprocess.DEVNULL, timeout=30, check=True)


def detect_highlight(
    video_path: str,
    duration: float,
    sample_fps: float = 2.0,
    thresh: float = 0.02,
) -> dict:
    """检测视频活动区间并选出最精彩片段；若为静止视频则自动兜底不报错。"""
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError("无法打开视频文件，请检查格式是否受支持")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(fps / sample_fps)))
    prev = None
    idx = 0
    scores = []  # 记录所有采样点 (时间秒, 动静分)

    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if idx % step != 0:
            idx += 1
            continue

        t = idx / fps
        small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (160, 90))
        small = cv2.GaussianBlur(small, (5, 5), 0)
        if prev is not None:
            diff = cv2.absdiff(small, prev)
            score = float((diff > 25).mean())
            scores.append((round(t, 2), score))
        prev = small
        idx += 1
    cap.release()

    avg_motion = sum(s for _, s in scores) / len(scores) if scores else 0.0
    peak_motion = max((s for _, s in scores), default=0.0)

    # 若视频本身不超过 20 秒，直接保留整段最完整自然
    if duration <= 20.0:
        return {
            "start": 0.0,
            "end": round(duration, 2),
            "peak": round(peak_motion, 4),
            "avg_motion": round(avg_motion, 4),
            "is_static": peak_motion < thresh,
        }

    # 聚合连续活动区间
    segments = []
    cur = None
    for t, score in scores:
        if score >= thresh:
            if cur is None:
                cur = {"start": t, "end": t, "peak": score}
            cur["end"] = t
            cur["peak"] = max(cur["peak"], score)
        else:
            if cur is not None:
                segments.append(cur)
                cur = None
    if cur is not None:
        segments.append(cur)

    # 合并间隔小于 2 秒的邻近活动片段
    merged = []
    for s in segments:
        if merged and s["start"] - merged[-1]["end"] < 2.0:
            merged[-1]["end"] = s["end"]
            merged[-1]["peak"] = max(merged[-1]["peak"], s["peak"])
        else:
            merged.append(s)

    # 情况 1：完全静止或极微弱晃动 -> 兜底截取前 20 秒
    if not merged:
        return {
            "start": 0.0,
            "end": round(min(duration, 20.0), 2),
            "peak": round(peak_motion, 4),
            "avg_motion": round(avg_motion, 4),
            "is_static": True,
        }

    # 情况 2：优先挑 15-40 秒内峰值最高的片段
    in_range = [s for s in merged if 15.0 <= (s["end"] - s["start"]) <= 40.0]
    if in_range:
        best = max(in_range, key=lambda s: s["peak"])
        start = max(0.0, best["start"] - 0.5)
        end = min(duration, best["end"] + 0.5)
        return {
            "start": round(start, 2),
            "end": round(end, 2),
            "peak": round(best["peak"], 4),
            "avg_motion": round(avg_motion, 4),
            "is_static": False,
        }

    # 情况 3：活动片段很长（>40s）或都偏短 -> 用 25 秒滑窗在 scores 中找平均能量最高区间
    win_sec = 25.0
    best_sum = -1.0
    best_win = (0.0, min(duration, win_sec))
    for i, (t_start, _) in enumerate(scores):
        if t_start + 8.0 > duration:
            break
        t_end = min(duration, t_start + win_sec)
        win_sum = sum(sc for tt, sc in scores[i:] if tt <= t_end)
        if win_sum > best_sum:
            best_sum = win_sum
            best_win = (t_start, t_end)

    return {
        "start": round(best_win[0], 2),
        "end": round(best_win[1], 2),
        "peak": round(peak_motion, 4),
        "avg_motion": round(avg_motion, 4),
        "is_static": peak_motion < thresh,
    }


def extract_frames(
    video_path: str,
    frames_dir: str,
    start: float,
    end: float,
    max_frames: int = 16,
    idx_offset: int = 0,
) -> list[dict]:
    """在指定时间区间内用 FFmpeg 快速抽帧（兼容 VFR/HEVC/静止视频及中文路径）。"""
    os.makedirs(frames_dir, exist_ok=True)
    span = max(0.1, end - start)
    # 短视频至少抽 4 帧，长区间最多抽 max_frames 帧
    count = min(max_frames, max(4, int(round(span / 2.2))))
    if span <= 4.0:
        count = 4

    results = []
    scale_vf = "scale='if(gt(iw,ih),min(896,iw),-2)':'if(gt(iw,ih),-2,min(896,ih))'"
    for i in range(count):
        ratio = (i + 0.5) / count
        t_abs = start + span * ratio
        t_rel = t_abs - start
        fname = f"frame_{idx_offset + i:03d}_{t_abs:06.1f}s.jpg"
        fpath = os.path.join(frames_dir, fname)

        cmd = [
            "ffmpeg", "-y", "-nostdin", "-v", "error",
            "-ss", f"{t_abs:.3f}",
            "-i", video_path,
            "-frames:v", "1",
            "-vf", scale_vf,
            "-q:v", "3",
            fpath,
        ]
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        if res.returncode == 0 and os.path.exists(fpath) and os.path.getsize(fpath) > 0:
            results.append({
                "time": round(t_abs, 2),
                "rel_time": round(t_rel, 2),
                "path": fpath,
                "name": fname,
            })

    if not results:
        raise ValueError("未能从视频中提取出任何画面帧")
    return results


def cut_clip(src_path: str, dst_path: str, start: float, end: float) -> None:
    """精确切片到目标路径（自动利用硬件加速转为标准 h264/aac MP4）。"""
    base_cmd = [
        "ffmpeg", "-y", "-nostdin", "-v", "error",
        "-ss", f"{start:.3f}",
        "-to", f"{end:.3f}",
        "-i", src_path,
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
    ]
    tail_args = ["-c:a", "aac", "-b:a", "192k", dst_path]
    try:
        subprocess.run([*base_cmd, *get_h264_encoder_args(), *tail_args], stdin=subprocess.DEVNULL, timeout=180, check=True)
    except subprocess.CalledProcessError:
        # 硬件编码遇到冷门色彩空间失败时，自动降级到 CPU libx264 保证成功
        subprocess.run([*base_cmd, *get_h264_encoder_args(force_cpu=True), *tail_args], stdin=subprocess.DEVNULL, timeout=180, check=True)
