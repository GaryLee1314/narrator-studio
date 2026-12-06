"""Gemini 多模态分析与时间轴结构化分镜解说生成客户端。"""
import base64
import json
import os
import time
import urllib.error
import urllib.request

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

STYLE_CATALOG = [
    {
        "id": "general",
        "name": "通用质感解说",
        "desc": "自然流畅、重点突出、节奏紧凑，适合任意题材视频",
        "prompt": "你是一名专业视频配音编导，请根据画面内容写出自然、有感染力、信息准确、像专业短片一样的旁白解说。",
    },
    {
        "id": "viral",
        "name": "爆款短视频",
        "desc": "前3秒抓人眼球，短句节奏快，适合抖音/小红书传播",
        "prompt": "你是一名爆款短视频文案高手，开头第一句必须吸睛有悬念或强画面感，语言口语化、有节奏感、不啰嗦。",
    },
    {
        "id": "sports",
        "name": "体育激情解说",
        "desc": "把任何画面动作都当成顶级赛事现场直播，反差感十足",
        "prompt": "你是一名专业体育赛事直播解说员，请把画面里主角的一举一动当成竞技动作来解说，有铺垫、有高潮、幽默但不尬。",
    },
    {
        "id": "vlog",
        "name": "温暖治愈旁白",
        "desc": "细腻温柔有呼吸感，适合生活日常、宠物、旅行记录",
        "prompt": "你是一名温暖细腻的Vlog旁白作者，擅长捕捉光影、神态与生活小确幸，用松弛治愈的语气陪伴观众看完整段画面。",
    },
    {
        "id": "documentary",
        "name": "纪录片/科普风",
        "desc": "沉稳克制、娓娓道来，适合产品展示、风景、知识画面",
        "prompt": "你是一名纪录片撰稿人，风格沉稳克制、观察入微，善于提炼画面质感、细节与背后的故事感。",
    },
    {
        "id": "humor",
        "name": "一本正经吐槽",
        "desc": "温和幽默、自带吐槽梗，让日常画面秒变搞笑短片",
        "prompt": "你是一名擅长冷幽默的脱口秀配音作者，用一本正经的播音腔调侃画面里的可爱或有趣细节，轻松好笑不生硬。",
    },
    {
        "id": "custom",
        "name": "自定义风格",
        "desc": "完全按照你在下方输入的角色设定与要求生成解说",
        "prompt": "",
    },
]


def _get_style_prompt(style_id: str, custom_prompt: str) -> str:
    """根据风格 ID 获取对应的角色指令。"""
    if style_id == "custom" and custom_prompt.strip():
        return custom_prompt.strip()
    for item in STYLE_CATALOG:
        if item["id"] == style_id and item["prompt"]:
            base = item["prompt"]
            if custom_prompt.strip():
                base += f"\n额外创作要求：{custom_prompt.strip()}"
            return base
    return STYLE_CATALOG[0]["prompt"]


def _normalize_segments(raw_segments: list[dict], win_start: float, win_end: float) -> list[dict]:
    """校验并修正模型返回的时间轴片段，保证严格落在 [win_start, win_end] 且不重叠。"""
    cleaned = []
    for item in raw_segments:
        txt = str(item.get("text", "")).strip()
        if not txt:
            continue
        st = max(win_start, min(float(item.get("start", win_start)), max(win_start, win_end - 0.5)))
        ed = max(st + 0.5, min(float(item.get("end", win_end)), win_end))
        cleaned.append({"start": round(st, 2), "end": round(ed, 2), "text": txt})

    if not cleaned:
        raise ValueError("模型未返回任何有效的分镜解说内容")

    cleaned.sort(key=lambda x: x["start"])
    # 确保相邻片段不交叉重叠
    for i in range(len(cleaned) - 1):
        if cleaned[i]["end"] > cleaned[i + 1]["start"] - 0.1:
            mid_end = max(cleaned[i]["start"] + 0.5, cleaned[i + 1]["start"] - 0.12)
            cleaned[i]["end"] = round(mid_end, 2)
            if cleaned[i + 1]["start"] < cleaned[i]["end"] + 0.1:
                cleaned[i + 1]["start"] = round(min(win_end - 0.4, cleaned[i]["end"] + 0.12), 2)
                cleaned[i + 1]["end"] = round(max(cleaned[i + 1]["start"] + 0.4, cleaned[i + 1]["end"]), 2)
    return cleaned


def _request_gemini_chunk(
    frames_chunk: list[dict],
    win_start: float,
    win_end: float,
    total_duration: float,
    role_prompt: str,
    is_static: bool,
    key: str,
    model: str,
    prev_tail: str = "",
) -> dict:
    """针对单个时间窗口向 Gemini 请求结构化分镜脚本。"""
    span = max(1.0, win_end - win_start)
    ideal_count = max(2, min(12, int(round(span / 4.5))))
    total_chars = max(14, int(round(span * 3.3)))

    static_hint = (
        "注意：检测到该视频画面变化很小（偏静态/微动），请重点描写主体神态、服装造型、构图光影或意境氛围，不要强行虚构不存在的剧烈动作。"
        if is_static
        else "请严格按照各时间点画面里真实出现的对象与动作来写，禁止凭空编造画面里没有的人物或道具。"
    )
    continuity_hint = (
        f"\n- 上一段结尾台词（请自然承接，不要重复开场白）：{prev_tail}"
        if prev_tail
        else ""
    )

    frame_timeline = "、".join(f"{f['time']:.1f}s" for f in frames_chunk)
    instruction = f"""{role_prompt}

【视频窗口信息】
- 全片总时长：{total_duration:.2f} 秒；当前需要解说的时间区间：{win_start:.2f}s 到 {win_end:.2f}s（时长 {span:.2f} 秒）
- 附带关键帧时间点（共 {len(frames_chunk)} 张，按时间先后排列）：{frame_timeline}
- 画面观察要求：{static_hint}{continuity_hint}

【严格时间轴与字数约束】
1. 请将当前 {win_start:.2f}s - {win_end:.2f}s 区间拆分成约 {ideal_count} 段连续的分镜解说（片段间留 0.15-0.3 秒停顿）。
2. 每段必须给出精确的 start（秒）和 end（秒），且 {win_start:.2f} <= start < end <= {win_end:.2f}，时间递增不重叠。
3. **极其重要——防超长字数上限**：为保证配音不抢拍、不加速，每秒最多按 3.3 个字计算！每句 text（含标点）必须控制在 `(end - start) * 3.3` 字以内，本区间总字数不超过 {total_chars} 字。短小精炼，宁少勿多。
4. text 中只写纯粹的口播解说词，不要序号、不要引号、不要“根据截图”等元话语。
5. title 为 15 字以内的片名，summary 为 30 字以内的画面内容概括。"""

    parts = [{"text": instruction}]
    for f in frames_chunk:
        parts.append({"text": f"[时间点 {f['time']:.1f}s 画面]"})
        with open(f["path"], "rb") as fp:
            b64 = base64.b64encode(fp.read()).decode("ascii")
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.72,
            "maxOutputTokens": 2048,
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING"},
                    "summary": {"type": "STRING"},
                    "segments": {
                        "type": "ARRAY",
                        "items": {
                            "type": "OBJECT",
                            "properties": {
                                "start": {"type": "NUMBER"},
                                "end": {"type": "NUMBER"},
                                "text": {"type": "STRING"},
                            },
                            "required": ["start", "end", "text"],
                        },
                    },
                },
                "required": ["title", "summary", "segments"],
            },
        },
    }

    raw_body = json.dumps(payload).encode("utf-8")
    url = API_URL.format(model=model)
    last_err = None
    resp_data = None

    # 针对模型临时过载(429/5xx)或瞬时网络波动做自动退避重试
    for attempt in range(4):
        req = urllib.request.Request(
            url,
            data=raw_body,
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:600]
            last_err = RuntimeError(f"Gemini API 请求失败 HTTP {e.code}: {detail}")
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(1.5 * (2 ** attempt))
                continue
            raise last_err
        except urllib.error.URLError as e:
            last_err = RuntimeError(f"Gemini API 网络连接异常: {e.reason}")
            if attempt < 3:
                time.sleep(1.5 * (2 ** attempt))
                continue
            raise last_err

    if resp_data is None:
        raise last_err or RuntimeError("Gemini API 调用失败")

    try:
        raw_text = resp_data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(raw_text)
    except (KeyError, IndexError, json.JSONDecodeError) as e:
        raise RuntimeError(f"Gemini 返回格式解析失败: {e}")

    return {
        "title": str(parsed.get("title") or "AI 视频解说").strip(),
        "summary": str(parsed.get("summary") or "").strip(),
        "segments": _normalize_segments(parsed.get("segments", []), win_start, win_end),
    }


def generate_storyboard(
    frames: list[dict],
    duration: float,
    style_id: str = "general",
    custom_prompt: str = "",
    is_static: bool = False,
    api_key: str = "",
    model: str = "gemini-2.5-flash",
    allow_env_key: bool = False,
) -> dict:
    """将时间轴关键帧发送给 Gemini；长视频自动按 40 秒分段生成后合并。"""
    env_key = os.environ.get("GEMINI_API_KEY", "").strip() if allow_env_key else ""
    key = api_key.strip() or env_key
    if not key:
        raise ValueError("请先在网页右上角填写你自己的 Gemini API Key（可在 aistudio.google.com/apikey 免费申请）")

    role_prompt = _get_style_prompt(style_id, custom_prompt)

    # 短中视频（<=45s）单次直接出全片；长视频按 ~40s 分窗确保每段都有充沛画面细节
    if duration <= 45.0:
        return _request_gemini_chunk(frames, 0.0, duration, duration, role_prompt, is_static, key, model)

    chunk_span = 40.0
    windows = []
    cur = 0.0
    while cur < duration:
        nxt = min(duration, cur + chunk_span)
        # 若最后尾段不足 10 秒，合并到前一段减少碎片
        if duration - nxt < 10.0 and nxt < duration:
            nxt = duration
        windows.append((round(cur, 2), round(nxt, 2)))
        cur = nxt

    all_segments = []
    title = "AI 视频解说"
    summary = ""
    prev_tail = ""

    for idx, (wst, wed) in enumerate(windows):
        sub_frames = [f for f in frames if wst - 0.5 <= f["time"] <= wed + 0.5]
        if not sub_frames:
            sub_frames = frames
        chunk_res = _request_gemini_chunk(
            sub_frames, wst, wed, duration, role_prompt, is_static, key, model, prev_tail=prev_tail
        )
        if idx == 0:
            title = chunk_res["title"]
            summary = chunk_res["summary"]
        all_segments.extend(chunk_res["segments"])
        if chunk_res["segments"]:
            prev_tail = chunk_res["segments"][-1]["text"]

    return {
        "title": title,
        "summary": summary,
        "segments": _normalize_segments(all_segments, 0.0, duration),
    }
