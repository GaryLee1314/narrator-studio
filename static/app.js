// 智能视频解说工作台前端脚本
const state = {
  jobId: null,
  clipDuration: 0,
  sourceUrl: "",
  workClipUrl: "",
  finalUrl: "",
  mode: "full",
  styleId: "general",
  hasEnvKey: false,
  authRequired: false,
  accessToken: localStorage.getItem("studio_access_token") || "",
  apiKey: localStorage.getItem("studio_api_key") || "",
  model: localStorage.getItem("studio_model") || "gemini-2.5-flash",
  segments: [],
  alignedInfo: [],
  busy: false,
};

const $ = (id) => document.getElementById(id);

function withToken(url) {
  if (!url || !state.accessToken) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}token=${encodeURIComponent(state.accessToken)}`;
}

async function parseJsonSafe(res) {
  const txt = await res.text();
  let data = null;
  try {
    data = JSON.parse(txt);
  } catch {
    data = null;
  }
  if (!res.ok) {
    const msg =
      data && data.detail
        ? data.detail
        : `请求失败 HTTP ${res.status}${res.status === 413 ? "（超过上传大小限制）" : ""}`;
    throw new Error(msg);
  }
  if (!data) throw new Error("服务器返回格式异常，请稍后重试");
  return data;
}

async function apiFetch(url, options = {}) {
  const headers = new Headers(options.headers || {});
  if (state.accessToken) {
    headers.set("X-Studio-Token", state.accessToken);
  }
  const res = await fetch(url, { ...options, headers });
  if (res.status === 401 && state.authRequired) {
    $("authModal").classList.add("show");
    throw new Error("访问口令无效或未验证，请先输入口令");
  }
  return res;
}

async function verifySavedToken() {
  if (!state.authRequired) return true;
  if (!state.accessToken) {
    $("authModal").classList.add("show");
    return false;
  }
  const res = await fetch("/api/auth/check", {
    headers: { "X-Studio-Token": state.accessToken },
  });
  if (!res.ok) {
    $("authModal").classList.add("show");
    return false;
  }
  return true;
}

async function init() {
  const res = await fetch("/api/config");
  const cfg = await parseJsonSafe(res);
  state.hasEnvKey = cfg.has_env_key;
  state.authRequired = Boolean(cfg.auth_required);
  if (!localStorage.getItem("studio_model") && cfg.default_model) {
    state.model = cfg.default_model;
  }
  $("selectModel").value = state.model;
  $("inputApiKey").value = state.apiKey;
  if (cfg.encoder && cfg.encoder !== "libx264") {
    const tag = $("encoderTag");
    tag.textContent = `GPU 加速: ${cfg.encoder}`;
    tag.hidden = false;
  }
  updateKeyBadge();
  await verifySavedToken();

  // 渲染风格列表
  const sg = $("styleGrid");
  sg.innerHTML = "";
  cfg.styles.forEach((st) => {
    const div = document.createElement("div");
    div.className = "style-item" + (st.id === state.styleId ? " active" : "");
    const nameEl = document.createElement("div");
    nameEl.className = "st-name";
    nameEl.textContent = st.name;
    const descEl = document.createElement("div");
    descEl.className = "st-desc";
    descEl.textContent = st.desc;
    div.append(nameEl, descEl);
    div.onclick = () => {
      state.styleId = st.id;
      sg.querySelectorAll(".style-item").forEach((el) => el.classList.remove("active"));
      div.classList.add("active");
    };
    sg.appendChild(div);
  });

  // 渲染音色下拉框
  const vs = $("voiceSelect");
  vs.innerHTML = "";
  cfg.voices.forEach((v) => {
    const opt = document.createElement("option");
    opt.value = v.id;
    opt.textContent = `${v.name} · ${v.desc}`;
    vs.appendChild(opt);
  });
}

function updateKeyBadge() {
  const ok = Boolean(state.apiKey.trim() || state.hasEnvKey);
  $("keyDot").className = "dot-status" + (ok ? "" : " missing");
  $("keyStatusText").textContent = state.apiKey.trim()
    ? `自定义 Key · ${state.model}`
    : state.hasEnvKey
    ? `环境变量 Key 已就绪 · ${state.model}`
    : "未检测到 API Key（点击配置）";
}

// 上传处理（大文件自动 4MB 分片上传）
const dropzone = $("dropzone");
const fileInput = $("fileInput");
dropzone.onclick = () => fileInput.click();
dropzone.ondragover = (e) => {
  e.preventDefault();
  dropzone.classList.add("dragover");
};
dropzone.ondragleave = () => dropzone.classList.remove("dragover");
dropzone.ondrop = (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  if (e.dataTransfer.files.length) uploadFile(e.dataTransfer.files[0]);
};
fileInput.onchange = () => {
  if (fileInput.files.length) uploadFile(fileInput.files[0]);
};

async function uploadFile(file) {
  if (state.busy) return;
  const CHUNK_SIZE = 4 * 1024 * 1024;
  try {
    let data;
    if (file.size <= CHUNK_SIZE * 2) {
      setBusy(true, 15, `正在上传并解析：${file.name}...`);
      const fd = new FormData();
      fd.append("file", file);
      const res = await apiFetch("/api/upload", { method: "POST", body: fd });
      data = await parseJsonSafe(res);
    } else {
      const totalChunks = Math.ceil(file.size / CHUNK_SIZE);
      const totalMB = (file.size / (1024 * 1024)).toFixed(1);
      setBusy(true, 3, `正在准备分片上传：${file.name}（共 ${totalMB} MB）...`);

      const initRes = await apiFetch("/api/upload/init", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename: file.name, size: file.size }),
      });
      const initData = await parseJsonSafe(initRes);
      const jobId = initData.job_id;

      for (let i = 0; i < totalChunks; i++) {
        const start = i * CHUNK_SIZE;
        const end = Math.min(file.size, start + CHUNK_SIZE);
        const blob = file.slice(start, end);
        const uploadedMB = (end / (1024 * 1024)).toFixed(1);
        const pct = Math.max(5, Math.min(90, Math.round(((i + 0.5) / totalChunks) * 85) + 5));
        setBusy(true, pct, `正在分片上传 (${i + 1}/${totalChunks})：${uploadedMB} / ${totalMB} MB`);

        let okChunk = false;
        let lastErr = null;
        for (let attempt = 0; attempt < 3; attempt++) {
          try {
            const fd = new FormData();
            fd.append("chunk", blob, `part_${i}`);
            const cRes = await apiFetch(
              `/api/upload/chunk?job_id=${encodeURIComponent(jobId)}&index=${i}`,
              { method: "POST", body: fd }
            );
            await parseJsonSafe(cRes);
            okChunk = true;
            break;
          } catch (e) {
            lastErr = e;
            await new Promise((r) => setTimeout(r, 800 * (attempt + 1)));
          }
        }
        if (!okChunk) throw lastErr || new Error(`分片 ${i + 1} 上传失败`);
      }

      setBusy(true, 93, "分片已全部传完，正在合并并解析视频信息...");
      const compRes = await apiFetch("/api/upload/complete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: jobId, filename: file.name, total_chunks: totalChunks }),
      });
      data = await parseJsonSafe(compRes);
    }

    state.jobId = data.job_id;
    state.sourceUrl = data.source_url;
    state.workClipUrl = data.source_url;
    state.clipDuration = data.info.duration;
    state.finalUrl = "";
    state.segments = [];
    state.alignedInfo = [];

    $("fileMeta").classList.add("show");
    $("metaName").textContent = data.orig_name;
    $("metaSpec").textContent = `${data.info.width}×${data.info.height} · ${data.info.fps}fps · ${data.info.duration.toFixed(1)}s`;
    $("metaAudio").textContent = data.info.has_audio ? "包含原声（可混音）" : "无音轨（纯画面）";

    $("btnViewSource").disabled = false;
    $("btnViewFinal").disabled = true;
    showVideo(state.sourceUrl, "source");
    resetDownloads();
    $("framesStrip").innerHTML = `<span style="color:var(--muted);font-size:12.5px;">准备就绪，点击左侧按钮开始抽取关键帧并分析</span>`;
    $("segList").innerHTML = "";
    $("warnList").textContent = "";
    $("storyMeta").textContent = "视频已上传，点击「一键 AI 生成解说成片」或「仅生成分镜台词」。";
    $("btnOneClick").disabled = false;
    $("btnAnalyzeOnly").disabled = false;
    $("btnAddSeg").disabled = true;
    $("btnReRender").disabled = true;
  } catch (err) {
    alert("上传失败：" + err.message);
  } finally {
    fileInput.value = "";
    setBusy(false);
  }
}

// 模式切换
$("modeTabs").querySelectorAll(".seg-tab").forEach((btn) => {
  btn.onclick = () => {
    state.mode = btn.dataset.mode;
    $("modeTabs").querySelectorAll(".seg-tab").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    $("modeHint").textContent =
      state.mode === "full"
        ? "按视频完整时长拆分多段分镜，从头到尾完整解说。"
        : "自动检测动静并裁剪 15–40 秒最精彩高能片段（静止视频自动兜底不报错）。";
  };
});

// 滑块显示
$("rateRange").oninput = () => {
  const v = Number($("rateRange").value);
  $("rateVal").textContent = (v >= 0 ? "+" : "") + v + "%";
};
$("bgmRange").oninput = () => {
  $("bgmVal").textContent = $("bgmRange").value + "%";
};

// 试听音色
$("btnPreviewVoice").onclick = async () => {
  const btn = $("btnPreviewVoice");
  btn.disabled = true;
  btn.textContent = "生成中...";
  try {
    const res = await apiFetch("/api/voice-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        voice: $("voiceSelect").value,
        rate_pct: Number($("rateRange").value),
      }),
    });
    const data = await parseJsonSafe(res);
    const audio = $("previewAudio");
    audio.src = withToken(data.audio_url);
    await audio.play();
  } catch (e) {
    alert("试听失败：" + e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "试听";
  }
};

// 轮询任务状态（支持瞬时网络波动重试）
async function pollTask(taskId) {
  let failCount = 0;
  while (true) {
    try {
      const res = await apiFetch(`/api/tasks/${taskId}`);
      const t = await parseJsonSafe(res);
      failCount = 0;
      setBusy(true, t.progress, t.stage);
      if (t.status === "done") return t.result;
      if (t.status === "error") throw new Error(t.error || "执行失败");
    } catch (err) {
      if (err.message && (err.message.includes("口令") || (!err.message.includes("HTTP") && !err.message.includes("fetch")))) {
        throw err;
      }
      failCount++;
      if (failCount >= 6) throw err;
    }
    await new Promise((r) => setTimeout(r, 700));
  }
}

// 一键出片
$("btnOneClick").onclick = async () => {
  if (!state.jobId || state.busy) return;
  setBusy(true, 5, "正在提交一键解说任务...");
  try {
    const res = await apiFetch("/api/oneclick", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        job_id: state.jobId,
        mode: state.mode,
        style_id: state.styleId,
        custom_prompt: $("customPrompt").value,
        voice: $("voiceSelect").value,
        rate_pct: Number($("rateRange").value),
        bgm_volume: Number($("bgmRange").value) / 100,
        burn_subtitles: $("burnSubCheck").checked,
        api_key: state.apiKey,
        model: state.model,
      }),
    });
    const startData = await parseJsonSafe(res);
    const result = await pollTask(startData.task_id);
    applyAnalyzeResult(result.analyze);
    applyRenderResult(result.render);
  } catch (err) {
    alert("处理失败：" + err.message);
  } finally {
    setBusy(false);
  }
};

// 仅分析生成脚本
$("btnAnalyzeOnly").onclick = async () => {
  if (!state.jobId || state.busy) return;
  setBusy(true, 5, "正在提交视频分析任务...");
  try {
    const res = await apiFetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        job_id: state.jobId,
        mode: state.mode,
        style_id: state.styleId,
        custom_prompt: $("customPrompt").value,
        api_key: state.apiKey,
        model: state.model,
      }),
    });
    const startData = await parseJsonSafe(res);
    const result = await pollTask(startData.task_id);
    applyAnalyzeResult(result);
  } catch (err) {
    alert("分析失败：" + err.message);
  } finally {
    setBusy(false);
  }
};

// 重新配音合成
$("btnReRender").onclick = async () => {
  if (!state.jobId || state.busy || !state.segments.length) return;
  syncSegmentsFromDOM();
  setBusy(true, 5, "正在按修改后的台词重新配音合成...");
  try {
    const res = await apiFetch("/api/render", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        job_id: state.jobId,
        segments: state.segments,
        voice: $("voiceSelect").value,
        rate_pct: Number($("rateRange").value),
        bgm_volume: Number($("bgmRange").value) / 100,
        burn_subtitles: $("burnSubCheck").checked,
      }),
    });
    const startData = await parseJsonSafe(res);
    const result = await pollTask(startData.task_id);
    applyRenderResult(result);
  } catch (err) {
    alert("合成失败：" + err.message);
  } finally {
    setBusy(false);
  }
};

function applyAnalyzeResult(data) {
  state.clipDuration = data.clip_duration;
  state.workClipUrl = data.work_clip_url;
  state.segments = data.storyboard.segments || [];
  state.alignedInfo = [];

  const staticTag = data.is_static ? " · 偏静态画面（已启用静态增强解说）" : "";
  const rangeStr =
    data.mode === "highlight"
      ? `精选片段 ${data.range.start.toFixed(1)}s-${data.range.end.toFixed(1)}s（时长 ${data.clip_duration.toFixed(1)}s）`
      : `整片时长 ${data.clip_duration.toFixed(1)}s`;
  const sm = $("storyMeta");
  sm.innerHTML = "";
  const strong = document.createElement("strong");
  strong.textContent = data.storyboard.title || "AI 视频解说";
  sm.append(strong, document.createTextNode(` · ${data.storyboard.summary || ""} ｜ ${rangeStr}${staticTag}`));

  // 渲染关键帧条（点击跳到对应时间点）
  $("frameInfo").textContent = `共提取 ${data.frames.length} 张关键帧（点击缩略图可跳转画面）`;
  const strip = $("framesStrip");
  strip.innerHTML = "";
  data.frames.forEach((f) => {
    const div = document.createElement("div");
    div.className = "frame-chip";
    const img = document.createElement("img");
    img.src = withToken(f.url);
    const sp = document.createElement("span");
    sp.textContent = `${f.time.toFixed(1)}s`;
    div.append(img, sp);
    div.onclick = () => seekVideoTo(f.time);
    strip.appendChild(div);
  });

  renderSegmentsDOM();
  $("btnAddSeg").disabled = false;
  $("btnReRender").disabled = false;
}

function applyRenderResult(data) {
  state.finalUrl = data.final_url;
  state.alignedInfo = data.aligned || [];
  renderSegmentsDOM();

  $("btnViewFinal").disabled = false;
  showVideo(state.finalUrl, "final");

  $("dlMp4").href = withToken(data.final_url + "&download=1");
  $("dlMp3").href = withToken(data.audio_url + "&download=1");
  $("dlSrt").href = withToken(data.srt_url + "&download=1");
  ["dlMp4", "dlMp3", "dlSrt"].forEach((id) => $(id).classList.remove("disabled"));

  if (data.warnings && data.warnings.length) {
    $("warnList").textContent = "对齐提示：" + data.warnings.join("；");
  } else {
    $("warnList").textContent = `音画严格对齐完成：成片时长 ${data.final_duration.toFixed(2)}s（与画面一致，无结尾定格）。`;
  }
}

function seekVideoTo(sec) {
  const vp = $("videoPlayer");
  if (vp.hidden) return;
  vp.currentTime = Math.max(0, Number(sec) || 0);
  vp.play().catch(() => {});
}

function renderSegmentsDOM() {
  const list = $("segList");
  list.innerHTML = "";
  state.segments.forEach((seg, idx) => {
    const row = document.createElement("div");
    row.className = "seg-row";

    const leftBox = document.createElement("div");
    const timeWrap = document.createElement("div");
    timeWrap.className = "time-inputs";

    const inStart = document.createElement("input");
    inStart.type = "number";
    inStart.step = "0.1";
    inStart.min = "0";
    inStart.value = seg.start;
    inStart.dataset.field = "start";

    const dash = document.createElement("span");
    dash.textContent = "-";

    const inEnd = document.createElement("input");
    inEnd.type = "number";
    inEnd.step = "0.1";
    inEnd.min = "0.5";
    inEnd.value = seg.end;
    inEnd.dataset.field = "end";

    const unit = document.createElement("span");
    unit.textContent = "s";
    timeWrap.append(inStart, dash, inEnd, unit);

    const badge = document.createElement("span");
    badge.className = "seg-badge";

    const ta = document.createElement("textarea");
    ta.dataset.field = "text";
    ta.value = seg.text;

    const updateBadge = (useAlign) => {
      const stVal = Number(inStart.value || 0);
      const edVal = Number(inEnd.value || 0);
      const dur = Math.max(0.5, edVal - stVal);
      const recChars = Math.max(4, Math.round(dur * 3.5));
      const align = useAlign ? state.alignedInfo.find((a) => a.index === idx) : null;
      if (align) {
        if (align.trimmed) {
          badge.className = "seg-badge warn";
          badge.textContent = `原声 ${align.raw_dur}s → 已加速微调至 ${align.aligned_dur}s`;
        } else {
          badge.className = "seg-badge ok";
          badge.textContent = `已对齐：${align.actual_start.toFixed(1)}s - ${align.actual_end.toFixed(1)}s（${align.aligned_dur}s）`;
        }
        return;
      }
      const len = ta.value.trim().length;
      if (len > recChars) {
        badge.className = "seg-badge warn";
        badge.textContent = `当前 ${len} 字（建议 ≤ ${recChars} 字，可能触发加速）`;
      } else {
        badge.className = "seg-badge";
        badge.textContent = `当前 ${len} 字 / 建议 ≤ ${recChars} 字`;
      }
    };

    updateBadge(true);
    ta.oninput = () => updateBadge(false);
    inStart.oninput = () => updateBadge(false);
    inEnd.oninput = () => updateBadge(false);

    leftBox.append(timeWrap, badge);

    const ops = document.createElement("div");
    ops.className = "seg-ops";
    const idxLabel = document.createElement("span");
    idxLabel.style.cssText = "font-size:11px;color:var(--muted);";
    idxLabel.textContent = `#${idx + 1}`;

    const btnSeek = document.createElement("button");
    btnSeek.type = "button";
    btnSeek.className = "btn-seek";
    btnSeek.textContent = "定位";
    btnSeek.onclick = () => seekVideoTo(inStart.value);

    const btnDel = document.createElement("button");
    btnDel.type = "button";
    btnDel.className = "btn-del";
    btnDel.textContent = "删除";
    btnDel.onclick = () => {
      syncSegmentsFromDOM();
      state.segments.splice(idx, 1);
      renderSegmentsDOM();
    };

    ops.append(idxLabel, btnSeek, btnDel);
    row.append(leftBox, ta, ops);
    list.appendChild(row);
  });
}

function syncSegmentsFromDOM() {
  const list = $("segList");
  const rows = list.querySelectorAll(".seg-row");
  const updated = [];
  rows.forEach((row) => {
    const start = Number(row.querySelector('input[data-field="start"]').value || 0);
    const end = Number(row.querySelector('input[data-field="end"]').value || 0);
    const text = row.querySelector('textarea[data-field="text"]').value.trim();
    if (text) updated.push({ start, end, text });
  });
  state.segments = updated;
}

$("btnAddSeg").onclick = () => {
  syncSegmentsFromDOM();
  const lastEnd = state.segments.length ? state.segments[state.segments.length - 1].end : 0;
  const st = Math.min(Math.max(0, lastEnd + 0.1), Math.max(0, state.clipDuration - 1.0));
  const ed = Math.min(state.clipDuration, st + 3.0);
  state.segments.push({ start: Number(st.toFixed(2)), end: Number(ed.toFixed(2)), text: "在这里补充新的解说词。" });
  renderSegmentsDOM();
};

function showVideo(url, kind) {
  $("stageEmpty").hidden = true;
  const vp = $("videoPlayer");
  vp.hidden = false;
  vp.src = withToken(url);
  $("btnViewSource").classList.toggle("active", kind === "source");
  $("btnViewFinal").classList.toggle("active", kind === "final");
}

$("btnViewSource").onclick = () => showVideo(state.workClipUrl || state.sourceUrl, "source");
$("btnViewFinal").onclick = () => {
  if (state.finalUrl) showVideo(state.finalUrl, "final");
};

function resetDownloads() {
  ["dlMp4", "dlMp3", "dlSrt"].forEach((id) => {
    $(id).href = "#";
    $(id).classList.add("disabled");
  });
}

function setBusy(busy, pct = 0, stage = "") {
  state.busy = busy;
  $("progressBanner").classList.toggle("show", busy);
  if (busy) {
    $("progressPct").textContent = pct + "%";
    $("progressFill").style.width = pct + "%";
    $("progressStage").textContent = stage;
  }
  ["btnOneClick", "btnAnalyzeOnly", "btnReRender"].forEach((id) => {
    const el = $(id);
    if (busy) el.disabled = true;
    else if (state.jobId) {
      if (id === "btnReRender") el.disabled = state.segments.length === 0;
      else el.disabled = false;
    }
  });
}

// 设置弹窗
$("btnOpenSettings").onclick = () => $("settingsModal").classList.add("show");
$("btnCloseModal").onclick = () => $("settingsModal").classList.remove("show");
$("btnSaveModal").onclick = () => {
  state.apiKey = $("inputApiKey").value.trim();
  state.model = $("selectModel").value;
  localStorage.setItem("studio_api_key", state.apiKey);
  localStorage.setItem("studio_model", state.model);
  updateKeyBadge();
  $("settingsModal").classList.remove("show");
};

// 历史任务弹窗与恢复/清理
$("btnOpenHistory").onclick = async () => {
  $("historyModal").classList.add("show");
  await refreshHistoryList();
};
$("btnCloseHistory").onclick = () => $("historyModal").classList.remove("show");

async function refreshHistoryList() {
  const box = $("histList");
  box.textContent = "正在加载...";
  try {
    const res = await apiFetch("/api/jobs");
    const data = await parseJsonSafe(res);
    if (!data.jobs.length) {
      box.innerHTML = `<span style="color:var(--muted);font-size:13px;">暂无历史任务记录</span>`;
      return;
    }
    box.innerHTML = "";
    data.jobs.forEach((j) => {
      const item = document.createElement("div");
      item.className = "hist-item";

      const img = document.createElement("img");
      if (j.thumb_url) img.src = withToken(j.thumb_url);

      const infoDiv = document.createElement("div");
      const titleDiv = document.createElement("div");
      titleDiv.className = "hist-title";
      titleDiv.textContent = j.title ? `${j.title}（${j.orig_name}）` : j.orig_name;
      const subDiv = document.createElement("div");
      subDiv.className = "hist-sub";
      subDiv.textContent = `${j.duration.toFixed(1)}s · 占用 ${j.size_mb} MB · ${j.has_final ? "已出成片" : "未合成"}`;
      infoDiv.append(titleDiv, subDiv);

      const ops = document.createElement("div");
      ops.className = "hist-ops";
      const btnLoad = document.createElement("button");
      btnLoad.type = "button";
      btnLoad.className = "btn-seek";
      btnLoad.textContent = "加载";
      btnLoad.onclick = () => loadHistoryJob(j.job_id);

      const btnRm = document.createElement("button");
      btnRm.type = "button";
      btnRm.className = "btn-del";
      btnRm.textContent = "删除";
      btnRm.onclick = async () => {
        await apiFetch(`/api/jobs/${j.job_id}`, { method: "DELETE" });
        await refreshHistoryList();
      };

      ops.append(btnLoad, btnRm);
      item.append(img, infoDiv, ops);
      box.appendChild(item);
    });
  } catch (err) {
    box.textContent = "加载失败：" + err.message;
  }
}

async function loadHistoryJob(jobId) {
  try {
    const res = await apiFetch(`/api/jobs/${jobId}`);
    const d = await parseJsonSafe(res);
    state.jobId = d.job_id;
    state.sourceUrl = d.source_url;
    state.workClipUrl = d.work_clip_url;
    state.clipDuration = (d.clip_info || d.info).duration;
    state.finalUrl = d.final_url || "";
    state.segments = (d.storyboard && d.storyboard.segments) || [];
    state.alignedInfo = [];

    $("fileMeta").classList.add("show");
    $("metaName").textContent = d.orig_name;
    $("metaSpec").textContent = `${d.info.width}×${d.info.height} · ${d.info.fps}fps · ${d.info.duration.toFixed(1)}s`;
    $("metaAudio").textContent = d.info.has_audio ? "包含原声（可混音）" : "无音轨（纯画面）";

    $("btnOneClick").disabled = false;
    $("btnAnalyzeOnly").disabled = false;
    $("btnViewSource").disabled = false;

    if (d.storyboard) {
      applyAnalyzeResult({
        job_id: d.job_id,
        mode: d.mode,
        range: d.range || { start: 0, end: d.info.duration },
        clip_duration: state.clipDuration,
        is_static: d.is_static,
        work_clip_url: d.work_clip_url,
        frames: d.frames,
        storyboard: d.storyboard,
      });
    }
    if (d.has_final) {
      $("btnViewFinal").disabled = false;
      showVideo(d.final_url, "final");
      $("dlMp4").href = withToken(d.final_url + "&download=1");
      $("dlMp3").href = withToken(d.audio_url + "&download=1");
      $("dlSrt").href = withToken(d.srt_url + "&download=1");
      ["dlMp4", "dlMp3", "dlSrt"].forEach((id) => $(id).classList.remove("disabled"));
    } else {
      $("btnViewFinal").disabled = true;
      showVideo(d.source_url, "source");
      resetDownloads();
    }
    $("historyModal").classList.remove("show");
  } catch (err) {
    alert("加载失败：" + err.message);
  }
}

$("btnVerifyToken").onclick = async () => {
  const tk = $("inputAccessToken").value.trim();
  $("authErrMsg").textContent = "";
  const res = await fetch("/api/auth/check", {
    headers: { "X-Studio-Token": tk },
  });
  if (!res.ok) {
    $("authErrMsg").textContent = "口令错误，请重试";
    return;
  }
  state.accessToken = tk;
  localStorage.setItem("studio_access_token", tk);
  $("authModal").classList.remove("show");
};

init();
