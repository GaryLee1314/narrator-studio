"""商用级分段配音、音画严格同步、混音与字幕烧录引擎。"""
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import edge_tts

from engine.video_utils import get_h264_encoder_args

# 精选商用中文配音音色库
VOICE_CATALOG = [
    {"id": "zh-CN-YunxiNeural", "name": "云希（活力男声）", "gender": "男", "desc": "阳光生动，适合体育/泛娱乐/Vlog解说"},
    {"id": "zh-CN-XiaoxiaoNeural", "name": "晓晓（温暖女声）", "gender": "女", "desc": "自然亲切，适合种草/治愈/生活记录"},
    {"id": "zh-CN-YunjianNeural", "name": "云健（激情解说）", "gender": "男", "desc": "浑厚有力，适合赛事/游戏/高燃混剪"},
    {"id": "zh-CN-XiaoyiNeural", "name": "晓伊（甜美少女）", "gender": "女", "desc": "清脆明快，适合萌宠/动漫/轻快解说"},
    {"id": "zh-CN-YunyangNeural", "name": "云扬（专业主播）", "gender": "男", "desc": "沉稳大气，适合纪录片/科普/新闻"},
    {"id": "zh-CN-liaoning-XiaobeiNeural", "name": "晓北（东北幽默）", "gender": "女", "desc": "自带喜剧感，适合搞笑吐槽类视频"},
]


def _run_cmd(cmd: list[str], cwd: str | None = None, timeout: int = 180) -> subprocess.CompletedProcess:
    """安全执行外部命令，禁止等待 stdin 并设置超时防止永久阻塞。"""
    return subprocess.run(
        cmd,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=True,
    )


def probe_audio_duration(audio_path: str) -> float:
    """使用 ffprobe 精确读取音频文件时长（秒）。"""
    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        audio_path,
    ]
    res = _run_cmd(cmd, timeout=30)
    data = json.loads(res.stdout)
    return float(data.get("format", {}).get("duration") or 0.0)


async def _synthesize_one(text: str, voice: str, rate_pct: int, out_path: str) -> None:
    """调用 edge-tts 异步生成单句语音，带超时控制与自动重试。"""
    rate_str = f"{rate_pct:+d}%"
    last_err = None
    for attempt in range(3):
        try:
            comm = edge_tts.Communicate(text=text, voice=voice, rate=rate_str)
            await asyncio.wait_for(comm.save(out_path), timeout=35.0)
            if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
                return
            last_err = RuntimeError("edge-tts 生成音频为空")
        except Exception as e:
            last_err = e
            await asyncio.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"语音合成超时或失败：{last_err}")


def _format_atempo_chain(factor: float) -> str:
    """构建合法的 ffmpeg atempo 滤镜链（单个 atempo 取值范围为 0.5~2.0）。"""
    parts = []
    remain = factor
    while remain > 2.0:
        parts.append("atempo=2.0")
        remain /= 2.0
    while remain < 0.5:
        parts.append("atempo=0.5")
        remain /= 0.5
    parts.append(f"atempo={remain:.4f}")
    return ",".join(parts)


def _adjust_audio_to_slot(src_mp3: str, dst_wav: str, raw_dur: float, slot_dur: float) -> tuple[float, bool]:
    """若音频超时则温和加速以严格适配画面窗口，返回 (实际时长, 是否被微调截断)。"""
    trimmed = False
    if raw_dur <= slot_dur:
        # 直接转为统一采样率 WAV 便于后续无损精度拼接混音
        cmd = ["ffmpeg", "-y", "-nostdin", "-v", "error", "-i", src_mp3, "-ar", "44100", "-ac", "2", dst_wav]
        _run_cmd(cmd, timeout=60)
        return raw_dur, trimmed

    factor = raw_dur / max(slot_dur, 0.35)
    # 商用听感安全上限：最多自然加速 1.35 倍，避免变成尖锐电子音
    applied_factor = min(factor, 1.35)
    atempo = _format_atempo_chain(applied_factor)

    if factor > 1.35:
        trimmed = True
        # 超过 1.35 倍仍略长时，裁剪到 slot_dur 并在最后 0.08s 做淡出
        fade_start = max(0.0, slot_dur - 0.08)
        af = f"{atempo},atrim=0:{slot_dur:.3f},afade=t=out:st={fade_start:.3f}:d=0.08"
    else:
        af = atempo

    cmd = [
        "ffmpeg", "-y", "-nostdin", "-v", "error",
        "-i", src_mp3,
        "-af", af,
        "-ar", "44100", "-ac", "2",
        dst_wav,
    ]
    _run_cmd(cmd, timeout=60)
    actual_dur = min(slot_dur, probe_audio_duration(dst_wav))
    return actual_dur, trimmed


def _fmt_srt_time(sec: float) -> str:
    """将秒数格式化为 SRT 标准时间戳 HH:MM:SS,mmm。"""
    ms_total = max(0, int(round(sec * 1000)))
    h = ms_total // 3600000
    m = (ms_total % 3600000) // 60000
    s = (ms_total % 60000) // 1000
    ms = ms_total % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _split_subtitle_chunks(text: str, start: float, end: float, max_chars: int = 20) -> list[tuple[float, float, str]]:
    """按标点把较长解说拆分成短字幕条，提升观感。"""
    clean = re.sub(r"\s+", " ", text).strip()
    if len(clean) <= max_chars:
        return [(start, end, clean)]

    pieces = [p.strip() for p in re.split(r"(?<=[，。！？；：、,.!?;])", clean) if p.strip()]
    # 合并过短碎片
    merged = []
    for p in pieces:
        if merged and len(merged[-1]) + len(p) <= max_chars:
            merged[-1] += p
        else:
            merged.append(p)

    # 若单段仍超长，按字数硬切
    final_pieces = []
    for m in merged:
        while len(m) > max_chars + 4:
            final_pieces.append(m[:max_chars])
            m = m[max_chars:]
        if m:
            final_pieces.append(m)

    total_len = sum(len(x) for x in final_pieces) or 1
    dur = max(0.2, end - start)
    cursor = start
    chunks = []
    for idx, piece in enumerate(final_pieces):
        part_dur = dur * (len(piece) / total_len)
        seg_end = end if idx == len(final_pieces) - 1 else min(end, cursor + part_dur)
        chunks.append((cursor, seg_end, piece.rstrip("，。、,")))
        cursor = seg_end
    return chunks


def write_srt(aligned_segments: list[dict], srt_path: str) -> None:
    """根据对齐后的时间轴写入标准 UTF-8 SRT 字幕文件。"""
    entries = []
    for seg in aligned_segments:
        entries.extend(_split_subtitle_chunks(seg["text"], seg["actual_start"], seg["actual_end"]))

    lines = []
    for idx, (st, ed, txt) in enumerate(entries, start=1):
        lines.append(f"{idx}\n{_fmt_srt_time(st)} --> {_fmt_srt_time(ed)}\n{txt}\n")

    with open(srt_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


async def _synthesize_cached(text: str, voice: str, rate_pct: int, tts_dir: str, raw_mp3: str) -> None:
    """按音色、语速与文本哈希缓存单句 TTS，局部改词重合成时未改句直接命中。"""
    key = hashlib.md5(f"{voice}|{rate_pct}|{text}".encode("utf-8")).hexdigest()[:16]
    cache_mp3 = os.path.join(tts_dir, f"cache_{key}.mp3")
    if os.path.exists(cache_mp3) and os.path.getsize(cache_mp3) > 0:
        shutil.copyfile(cache_mp3, raw_mp3)
        return
    await _synthesize_one(text, voice, rate_pct, cache_mp3)
    shutil.copyfile(cache_mp3, raw_mp3)


async def _process_one_segment(
    idx: int,
    seg: dict,
    slot_dur: float,
    clip_duration: float,
    tts_dir: str,
    voice: str,
    rate_pct: int,
    sem: asyncio.Semaphore,
) -> tuple[dict, str | None]:
    """在并发信号量保护下完成单句合成、原生语速适配与窗口校准。"""
    async with sem:
        st = seg["start"]
        raw_mp3 = os.path.join(tts_dir, f"raw_{idx:02d}.mp3")
        aligned_wav = os.path.join(tts_dir, f"aligned_{idx:02d}.wav")

        await _synthesize_cached(seg["text"], voice, rate_pct, tts_dir, raw_mp3)
        raw_dur = await asyncio.to_thread(probe_audio_duration, raw_mp3)

        # 若超出画面窗口超过 5%，优先通过 TTS 原生语速重配（比后期音频拉伸更自然）
        if raw_dur > slot_dur * 1.05:
            base_speed = max(0.7, 1.0 + rate_pct / 100.0)
            needed_speed = base_speed * (raw_dur / max(slot_dur, 0.35)) * 1.02
            native_rate = min(45, max(rate_pct + 5, int(round((needed_speed - 1.0) * 100))))
            if native_rate > rate_pct:
                await _synthesize_cached(seg["text"], voice, native_rate, tts_dir, raw_mp3)
                raw_dur = await asyncio.to_thread(probe_audio_duration, raw_mp3)

        actual_dur, trimmed = await asyncio.to_thread(_adjust_audio_to_slot, raw_mp3, aligned_wav, raw_dur, slot_dur)
        warn = f"第 {idx + 1} 句台词较长，已自动加速并微调至 {slot_dur:.1f}s" if trimmed else None

        return {
            "index": idx,
            "wav": aligned_wav,
            "text": seg["text"],
            "actual_start": round(st, 3),
            "actual_end": round(min(clip_duration, st + actual_dur), 3),
            "raw_dur": round(raw_dur, 2),
            "aligned_dur": round(actual_dur, 2),
            "slot_dur": round(slot_dur, 2),
            "trimmed": trimmed,
        }, warn


async def render_aligned_narration(
    segments: list[dict],
    clip_duration: float,
    job_dir: str,
    voice: str,
    rate_pct: int,
) -> dict:
    """并发分段合成语音并严格对齐到视频时间轴，输出 narration.mp3 与 subtitles.srt。"""
    tts_dir = os.path.join(job_dir, "tts_parts")
    os.makedirs(tts_dir, exist_ok=True)

    # 清洗并排序时间轴，保证不越界
    valid_segs = []
    for s in sorted(segments, key=lambda x: float(x.get("start", 0.0))):
        txt = str(s.get("text", "")).strip()
        if not txt:
            continue
        st = max(0.0, min(float(s.get("start", 0.0)), max(0.0, clip_duration - 0.4)))
        ed = max(st + 0.4, min(float(s.get("end", clip_duration)), clip_duration))
        valid_segs.append({"start": st, "end": ed, "text": txt})

    if not valid_segs:
        raise ValueError("没有可合成的有效台词内容")

    sem = asyncio.Semaphore(4)
    tasks = []
    for i, seg in enumerate(valid_segs):
        st = seg["start"]
        # 允许使用到下一句开播前 0.12 秒为止，最大化自然口播空间
        next_st = valid_segs[i + 1]["start"] - 0.12 if i + 1 < len(valid_segs) else clip_duration
        slot_dur = max(0.5, min(clip_duration - st, max(seg["end"] - st, next_st - st)))
        tasks.append(_process_one_segment(i, seg, slot_dur, clip_duration, tts_dir, voice, rate_pct, sem))

    results = await asyncio.gather(*tasks)
    aligned = [r[0] for r in results]
    warnings = [r[1] for r in results if r[1]]

    # 通过 adelay + amix 把所有句精确安放在对应毫秒刻度，输出严格等于 clip_duration 的解说音轨
    narration_mp3 = os.path.join(job_dir, "narration.mp3")
    cmd = ["ffmpeg", "-y", "-nostdin", "-v", "error"]
    filter_parts = []
    mix_labels = []
    for idx, item in enumerate(aligned):
        cmd.extend(["-i", item["wav"]])
        delay_ms = int(round(item["actual_start"] * 1000))
        lbl = f"a{idx}"
        filter_parts.append(f"[{idx}:a]adelay={delay_ms}|{delay_ms}[{lbl}]")
        mix_labels.append(f"[{lbl}]")

    if len(aligned) == 1:
        filter_parts.append(
            f"{mix_labels[0]}apad=whole_dur={clip_duration:.3f}[outa]"
        )
    else:
        filter_parts.append(
            f"{''.join(mix_labels)}amix=inputs={len(aligned)}:normalize=0:dropout_transition=0,"
            f"apad=whole_dur={clip_duration:.3f}[outa]"
        )

    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "[outa]",
        "-t", f"{clip_duration:.3f}",
        "-c:a", "libmp3lame",
        "-b:a", "192k",
        narration_mp3,
    ])
    await asyncio.to_thread(_run_cmd, cmd, None, 120)

    srt_path = os.path.join(job_dir, "subtitles.srt")
    await asyncio.to_thread(write_srt, aligned, srt_path)

    return {
        "narration_mp3": narration_mp3,
        "srt_path": srt_path,
        "aligned": aligned,
        "warnings": warnings,
    }


def _build_compose_cmd(
    video_path: str,
    narration_mp3: str,
    srt_name: str,
    out_mp4: str,
    clip_duration: float,
    has_audio: bool,
    bgm_volume: float,
    burn_subtitles: bool,
    video_height: int,
    video_codec: str,
    force_cpu: bool = False,
) -> list[str]:
    """构建最终音画合成与字幕压制的 FFmpeg 命令。"""
    cmd = ["ffmpeg", "-y", "-nostdin", "-v", "error", "-i", video_path, "-i", narration_mp3]

    # 音频混合逻辑：sidechaincompress 自动闪避 + alimiter 限幅防破音
    if has_audio and bgm_volume > 0.01:
        idle_vol = min(1.0, max(bgm_volume * 1.45, bgm_volume))
        audio_filter = (
            f"[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"volume={idle_vol:.2f}[bgm_base];"
            f"[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"volume=1.05,asplit=2[vo_sc][vo_mix];"
            f"[bgm_base][vo_sc]sidechaincompress=threshold=0.02:ratio=6:attack=80:release=400[bgm_ducked];"
            f"[bgm_ducked][vo_mix]amix=inputs=2:duration=first:normalize=0,"
            f"alimiter=limit=0.95,apad=whole_dur={clip_duration:.3f}[finala]"
        )
    else:
        audio_filter = f"[1:a]alimiter=limit=0.95,apad=whole_dur={clip_duration:.3f}[finala]"

    if burn_subtitles:
        font_size = 15 if video_height >= 1000 else 17
        style = (
            f"FontName=Microsoft YaHei,FontSize={font_size},"
            f"PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BackColour=&H70000000,"
            f"BorderStyle=1,Outline=2,Shadow=1,MarginV=24,Alignment=2"
        )
        vf = f"[0:v]scale=trunc(iw/2)*2:trunc(ih/2)*2,subtitles={srt_name}:force_style='{style}'[finalv]"
        cmd.extend([
            "-filter_complex", f"{vf};{audio_filter}",
            "-map", "[finalv]",
            "-map", "[finala]",
            *get_h264_encoder_args(force_cpu=force_cpu),
            "-c:a", "aac",
            "-b:a", "192k",
            "-t", f"{clip_duration:.3f}",
            out_mp4,
        ])
    else:
        v_codec_args = (
            ["-c:v", "copy"]
            if video_codec == "h264"
            else get_h264_encoder_args(force_cpu=force_cpu)
        )
        cmd.extend([
            "-filter_complex", audio_filter,
            "-map", "0:v",
            "-map", "[finala]",
            *v_codec_args,
            "-c:a", "aac",
            "-b:a", "192k",
            "-t", f"{clip_duration:.3f}",
            out_mp4,
        ])
    return cmd


def compose_final_video(
    video_path: str,
    narration_mp3: str,
    srt_path: str,
    out_mp4: str,
    clip_duration: float,
    has_audio: bool,
    bgm_volume: float = 0.18,
    burn_subtitles: bool = True,
    video_height: int = 1280,
    video_codec: str = "h264",
) -> None:
    """将画面、解说音频、自动闪避混音后的原声及可选烧录字幕合成为最终成片（支持 GPU 加速与自动降级）。"""
    job_dir = os.path.dirname(os.path.abspath(srt_path))
    srt_name = os.path.basename(srt_path)
    cmd = _build_compose_cmd(
        video_path, narration_mp3, srt_name, out_mp4, clip_duration,
        has_audio, bgm_volume, burn_subtitles, video_height, video_codec, force_cpu=False,
    )
    try:
        _run_cmd(cmd, cwd=job_dir, timeout=240)
    except subprocess.CalledProcessError:
        # 硬件编码器偶发不兼容时回退 CPU libx264 重试
        fallback_cmd = _build_compose_cmd(
            video_path, narration_mp3, srt_name, out_mp4, clip_duration,
            has_audio, bgm_volume, burn_subtitles, video_height, video_codec, force_cpu=True,
        )
        _run_cmd(fallback_cmd, cwd=job_dir, timeout=240)
