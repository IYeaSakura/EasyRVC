/* The main conversion tab: upload, queue, poll, show the result. */

import { api } from "../core/api.js";
import { $, $$, escapeHtml } from "../core/dom.js";
import { fmt } from "../core/format.js";
import { logRows, normalizeLogs } from "../core/logs.js";
import { DEFAULTS, state } from "../core/state.js";
import { toast } from "../core/toast.js";
import {
  clearCanvas,
  drawFromArrayBuffer,
  drawFromUrl,
  drawPeaks,
  drawPlaceholder,
  redrawCanvases,
  validateAudioFile,
} from "../core/waveform.js";
import {
  currentDevice,
  currentF0,
  setDevice,
  setF0,
  setMode,
  updateSegmentHint,
  updateSliderLabels,
} from "./controls.js";
import { applyModelParams, currentModelId, forgetModelParams, rememberModelParams, updateActiveModelInfo } from "./models.js";
import { restorePreferences, savePreferences } from "./prefs.js";
import { activateTab } from "../nav.js";
import { openSettingsSection } from "./settings.js";
import { loadRecentSidebar, loadResearch } from "./research.js";

const POLL_MS = 700;

/* --------------------------------------------------------------- file input */
export async function handleFile(file) {
  const problem = validateAudioFile(file);
  if (problem) {
    toast(problem, "error");
    return;
  }
  clearFile(false);
  state.file = file;
  state.inputUrl = URL.createObjectURL(file);
  $("#dropzone").hidden = true;
  $("#fileCard").hidden = false;
  $("#fileName").textContent = file.name;
  $("#fileSub").textContent = `${fmt.bytes(file.size)} · 正在读取时长…`;

  const player = $("#inputAudio");
  player.src = state.inputUrl;
  player.onloadedmetadata = () => {
    const duration = Number.isFinite(player.duration) ? player.duration : 0;
    $("#fileSub").textContent = `${fmt.sec(duration, 1)} · ${fmt.bytes(file.size)} · ${file.type || "audio"}`;
    $("#fileMeta").textContent = `${fmt.sec(duration, 1)} · ${fmt.bytes(file.size)}`;
  };
  player.onerror = () => {
    $("#fileSub").textContent = `${fmt.bytes(file.size)} · 浏览器无法预览，仍可提交转换`;
  };
  player.load();

  const decoded = await drawFromArrayBuffer(await file.arrayBuffer(), $("#inputWave"), "#38bdf8");
  if (!decoded) return;
  state.inputPeaks = decoded.peaks;
  $("#fileSub").textContent = `${fmt.sec(decoded.duration, 1)} · ${fmt.bytes(file.size)} · ${file.type || "audio"}`;
  $("#fileMeta").textContent = `${fmt.sec(decoded.duration, 1)} · ${fmt.bytes(file.size)}`;
}

export function clearFile(showDrop = true) {
  if (state.inputUrl) URL.revokeObjectURL(state.inputUrl);
  state.file = null;
  state.inputUrl = null;
  state.inputPeaks = null;
  $("#fileInput").value = "";
  $("#inputAudio").removeAttribute("src");
  $("#fileCard").hidden = true;
  if (showDrop) $("#dropzone").hidden = false;
  $("#fileMeta").textContent = "WAV · MP3 · FLAC · OGG";
  clearCanvas($("#inputWave"));
}

/* ------------------------------------------------------------------- submit */
export async function startConversion() {
  if (state.busy) return;
  if (!state.file) {
    toast("先选择一段音频", "error");
    return;
  }
  if (!state.system) {
    toast("后端尚未就绪", "error");
    return;
  }
  const model = state.models.find((m) => m.id === $("#modelSelect").value);
  if (!model?.ready) {
    toast("模型文件未就绪，请先下载", "error");
    return;
  }

  const form = new FormData();
  form.append("file", state.file, state.file.name);
  form.append("device", currentDevice());
  form.append("f0_device", currentF0());
  form.append("pitch", $("#pitch").value);
  form.append("index_rate", $("#indexRate").value);
  form.append("protect", $("#protect").value);
  form.append("rms_mix", $("#rmsMix").value);
  form.append("f0_method", $("#f0Method").value);
  form.append("model_id", model.id);
  form.append("keep_accompaniment", state.keepAccompaniment ? "true" : "false");
  form.append("segment_seconds", $("#segmentSeconds").value);
  form.append("segment_action", $("#segmentAction").value);
  form.append("f0_min", $("#cvF0Min").value);
  form.append("f0_max", $("#cvF0Max").value);
  form.append("f0_clip", $("#cvF0Clip").value);
  form.append("octave_protect", $("#cvOctave").value);
  form.append("index_smoothing", $("#cvIndexSmooth").value);
  form.append("clear_protect", $("#cvClearProtect").value);
  form.append("post_chain", $("#cvPostChain").value);
  form.append("loudness_normalize", $("#cvLoudness").value);
  form.append("separation_backend", $("#cvSeparationBackend")?.value || "htdemucs");
  form.append("separation_shifts", $("#cvSeparationShifts")?.value || "1");
  form.append("separation_overlap", $("#cvSeparationOverlap")?.value || "0.25");
  form.append("residual_suppression", $("#cvResidual")?.value || "0");
  form.append("denoise", $("#cvDenoise")?.value || "0");

  state.busy = true;
  state.job = null;
  state.outputPeaks = null;
  $("#resultPanel").hidden = true;
  $("#progressPanel").hidden = false;
  $("#progressFill").style.width = "0%";
  $("#progressPercent").textContent = "0%";
  $("#progressStage").textContent = "正在上传…";
  $("#consoleLines").innerHTML = "";
  if ($("#runtimeConsole")) $("#runtimeConsole").open = true;
  state.logs = [];
  addLog(`上传 ${state.file.name}（${fmt.bytes(state.file.size)}）`);
  $("#convertBtn").disabled = true;
  $("#convertBtn .convert-btn-main").textContent = "转换中…";
  $("#convertBtn .convert-btn-sub").textContent = "任务已进入队列";
  $("#progressPanel").scrollIntoView({ behavior: "smooth", block: "center" });

  try {
    const payload = await api("/api/convert", { method: "POST", body: form });
    state.job = payload.job;
    state.startedAt = Date.now();
    setStepper(0.02, "正在加载模型…");
    startTicker();
    pollJob(payload.job.id);
  } catch (error) {
    finishBusy();
    $("#progressPanel").hidden = true;
    toast(error.message, "error");
  }
}

/* ------------------------------------------------------------------ polling */
function startTicker() {
  stopTicker();
  state.tickTimer = setInterval(() => {
    if (!state.job) return;
    const elapsed = state.job.elapsed || (Date.now() - state.startedAt) / 1000;
    $("#elapsed").textContent = fmt.clock(elapsed);
  }, 250);
}

function stopTicker() {
  if (state.tickTimer) clearInterval(state.tickTimer);
  state.tickTimer = null;
}

function stopPolling() {
  if (state.pollTimer) clearTimeout(state.pollTimer);
  state.pollTimer = null;
}

function finishBusy() {
  state.busy = false;
  $("#convertBtn").disabled = false;
  $("#convertBtn .convert-btn-main").textContent = "开始转换";
  $("#convertBtn .convert-btn-sub").textContent = "本地 GPU / CPU 推理";
  stopTicker();
}

export async function pollJob(jobId) {
  stopPolling();
  try {
    const job = await api(`/api/jobs/${jobId}`);
    state.job = job;
    updateProgress(job);
    if (job.status === "done") {
      stopPolling();
      finishBusy();
      renderResult(job);
      setTimeout(() => {
        $("#progressPanel").hidden = true;
      }, 700);
      toast("转换完成", "success");
      loadResearch();
      loadRecentSidebar();
      return;
    }
    if (["failed", "cancelled", "interrupted"].includes(job.status)) {
      stopPolling();
      finishBusy();
      const message =
        job.status === "failed"
          ? job.error || "转换失败"
          : job.status === "cancelled"
            ? "任务已取消"
            : "服务重启，任务中断";
      $("#progressStage").textContent = message;
      addLog(message);
      toast(message, "error");
      return;
    }
    state.pollTimer = setTimeout(() => pollJob(jobId), POLL_MS);
  } catch (error) {
    stopPolling();
    finishBusy();
    toast(error.message, "error");
  }
}

function updateProgress(job) {
  const progress = Number(job.progress || 0);
  $("#progressFill").style.width = `${Math.max(1, progress * 100)}%`;
  $("#progressPercent").textContent = fmt.pct(progress);
  $("#progressStage").textContent = job.stage || "处理中…";
  $("#elapsed").textContent = fmt.clock(job.elapsed || (Date.now() - state.startedAt) / 1000);
  if (normalizeLogs(job.logs).length) {
    renderServerLogs(job.logs);
  } else if (job.stage && job.stage !== state.lastStage) {
    addLog(job.stage);
    state.lastStage = job.stage;
  }
  setStepper(progress, job.stage);
  if (job.status === "running") {
    $("#progressTitle").textContent =
      currentDevice() === "gpu" ? "GPU 正在雕琢声音…" : "CPU 正在慢慢雕琢…";
  }
}

function stageIndex(progress) {
  if (progress < 0.08) return 0;
  if (progress < 0.45) return 1;
  if (progress < 0.48) return 2;
  if (progress < 0.62) return 3;
  if (progress < 0.93) return 4;
  return 5;
}

function setStepper(progress, label) {
  const index = stageIndex(progress);
  $$("#stepper .step").forEach((step, i) => {
    step.classList.toggle("is-active", i === index && progress < 1);
    step.classList.toggle("is-done", i < index || progress >= 1);
  });
  if (label && progress < 1) $("#progressTitle").textContent = label;
  if (progress >= 1) $("#progressTitle").textContent = "转换完成";
}

function renderServerLogs(logs) {
  const lines = $("#consoleLines");
  if (!lines) return;
  const entries = normalizeLogs(logs);
  if ($("#logCount")) $("#logCount").textContent = String(entries.length);
  lines.innerHTML = logRows(entries);
  lines.scrollTop = lines.scrollHeight;
}

export function addLog(message) {
  if (!message) return;
  state.logs.push(message);
  if (state.logs.length > 60) state.logs.shift();
  const lines = $("#consoleLines");
  if (!lines) return;
  lines.innerHTML = state.logs
    .map(
      (line) =>
        `<div><time>--:--:--</time><em>local</em><span>${escapeHtml(line)}</span></div>`,
    )
    .join("");
  lines.scrollTop = lines.scrollHeight;
}

async function cancelJob() {
  if (!state.job || !state.busy) return;
  try {
    await api(`/api/jobs/${state.job.id}/cancel`, { method: "POST" });
    addLog("已请求取消，等待当前分段结束…");
    $("#cancelBtn").disabled = true;
  } catch (error) {
    toast(error.message, "error");
  }
}

/* ------------------------------------------------------------------- result */
function renderResultLogs(logs) {
  const entries = normalizeLogs(logs);
  const box = $("#resultLogLines");
  const block = $("#resultConsole");
  if (!box || !block) return;
  block.hidden = !entries.length;
  if (!entries.length) return;
  if ($("#resultLogCount")) $("#resultLogCount").textContent = String(entries.length);
  box.innerHTML = logRows(entries);
  box.scrollTop = box.scrollHeight;
}

export function renderResult(job) {
  const metrics = job.metrics || {};
  const inputUrl = job.input_url || `/api/jobs/${job.id}/input`;
  const outputUrl = job.audio_url || `/api/jobs/${job.id}/audio`;
  $("#originalPlayer").src = inputUrl;
  $("#resultPlayer").src = outputUrl;
  $("#downloadWav").href = `${outputUrl}?download=1`;
  $("#downloadMp3").href = `/api/jobs/${job.id}/audio?format=mp3`;
  $("#downloadMp3").title = "若 MP3 编码器可用则下载";

  const total = metrics.total_s ?? metrics.elapsed_mean_s ?? job.elapsed;
  const values = [
    ["总耗时", fmt.sec(total), metrics.keep_accompaniment ? "含分离 + 混音" : "纯人声转换"],
    ["RTF", fmt.rtf(metrics.rtf), metrics.keep_accompaniment ? "端到端 · 含分离" : "越低越快"],
    ["Speed", metrics.speed_x ? `${metrics.speed_x}×` : "—", "音频 / 总耗时"],
    ["峰值显存", fmt.mb(metrics.peak_vram_mb), metrics.device === "gpu" ? "allocated" : "CPU 模式"],
    ["人声分离", metrics.keep_accompaniment ? fmt.sec(metrics.separation_s, 2) : "已跳过", metrics.keep_accompaniment ? "Demucs · 伴奏保留" : "纯人声模式"],
    ["F0 提取", fmt.sec(metrics.f0_seconds, 3), `${metrics.f0_device || "cpu"} · ${metrics.f0_method || "rmvpe"}`],
    ["声码器推理", fmt.sec(metrics.inference_seconds, 3), `${metrics.segments || "—"} 段 · RVC RTF ${fmt.rtf(metrics.rvc_rtf)}`],
    ["模型加载", metrics.model_load_s ? fmt.sec(metrics.model_load_s) : "已缓存", metrics.faiss_ready ? "FAISS ready" : "FAISS 未安装"],
    ["索引", metrics.index_used ? `ON · ${Number(metrics.index_rate).toFixed(2)}` : "OFF", metrics.index_available ? "可用" : "未启用"],
    ["混音", metrics.keep_accompaniment ? fmt.sec(metrics.mix_s, 2) : "—", metrics.keep_accompaniment ? "人声 + 原伴奏" : "单声道 WAV"],
  ];
  $("#metricsGrid").innerHTML = values
    .map(
      ([label, value, sub]) => `
      <div class="metric"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong><small>${escapeHtml(sub)}</small></div>
    `,
    )
    .join("");

  $("#resultFootnote").textContent = `${metrics.model_label || "Feiyu"} · ${String(metrics.device || job.device).toUpperCase()} · ${metrics.audio_duration_s || "?"}s 输入 · ${metrics.output_sr || 40000} Hz ${metrics.keep_accompaniment ? "立体声 + 伴奏" : "单声道"} 输出`;
  renderResultLogs(job.logs);

  state.outputPeaks = metrics.waveform || null;
  $("#resultPanel").hidden = false;
  requestAnimationFrame(() => {
    if (state.outputPeaks) drawPeaks($("#resultWave"), state.outputPeaks, "#2dd4bf");
    drawFromUrl(inputUrl, $("#originalWave"), "#38bdf8");
    $("#resultPanel").scrollIntoView({ behavior: "smooth", block: "start" });
  });

  const segments = job.segments || metrics.segment_files || [];
  const segmentBlock = $("#segmentBlock");
  if (segments.length) {
    segmentBlock.hidden = false;
    $("#segmentList").innerHTML = segments
      .map(
        (segment) => `
        <div class="segment-item">
          <span>SEG ${String(segment.index).padStart(2, "0")} · ${fmt.sec(segment.duration, 1)}</span>
          <a href="${segment.audio_url || `/api/jobs/${job.id}/segments/${segment.index}/audio`}" download>下载 ↓</a>
        </div>`,
      )
      .join("");
  } else {
    segmentBlock.hidden = true;
  }

  $("#cancelBtn").disabled = false;
  $("#elapsed").textContent = fmt.clock(job.elapsed || 0);
  setStepper(1, "转换完成");
}

/* --------------------------------------------------------------- open by id */
export async function openConvertJob(jobId) {
  try {
    const job = await api(`/api/jobs/${jobId}`);
    state.job = job;
    state.outputPeaks = null;
    activateTab("convert");
    if (job.status === "done") {
      $("#progressPanel").hidden = true;
      renderResult(job);
      return;
    }
    if (["failed", "cancelled", "interrupted"].includes(job.status)) {
      $("#progressPanel").hidden = true;
      toast(job.error || "该任务没有可用结果", "error");
      return;
    }
    // Still queued or running: attach the live progress UI instead of an empty
    // result panel, so a freshly queued cover shows its progress.
    state.busy = true;
    state.startedAt = Date.now();
    $("#resultPanel").hidden = true;
    $("#progressPanel").hidden = false;
    $("#consoleLines").innerHTML = "";
    state.logs = [];
    $("#convertBtn").disabled = true;
    $("#convertBtn .convert-btn-main").textContent = "转换中…";
    updateProgress(job);
    startTicker();
    pollJob(jobId);
  } catch (error) {
    toast(error.message, "error");
  }
}

/* ------------------------------------------------------------------ binding */
export function bindFileInput() {
  const dropzone = $("#dropzone");
  const input = $("#fileInput");
  dropzone.addEventListener("click", () => input.click());
  dropzone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      input.click();
    }
  });
  input.addEventListener("change", () => {
    if (input.files?.[0]) handleFile(input.files[0]);
    input.value = "";
  });
  ["dragenter", "dragover"].forEach((name) =>
    dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dropzone.classList.add("is-drag");
    }),
  );
  ["dragleave", "drop"].forEach((name) =>
    dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dropzone.classList.remove("is-drag");
    }),
  );
  dropzone.addEventListener("drop", (event) => {
    const file = event.dataTransfer?.files?.[0];
    if (file) handleFile(file);
  });
  $("#removeFile").addEventListener("click", clearFile);
  $("#againBtn").addEventListener("click", () => {
    $("#resultPanel").hidden = true;
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
  $("#cancelBtn").addEventListener("click", cancelJob);
  $("#convertBtn").addEventListener("click", startConversion);
}

export function bindConvertKeys() {
  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      startConversion();
    }
  });
  window.addEventListener("resize", () => {
    if (state.job?.status === "done") redrawCanvases();
  });
}

export function bindConvertControls() {
  $("#deviceSeg").addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (!button || button.disabled) return;
    setDevice(button.dataset.device);
    savePreferences();
  });
  $("#f0Seg").addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (!button || button.disabled) return;
    setF0(button.dataset.f0);
    savePreferences();
  });
  $("#modeSeg").addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (!button) return;
    setMode(button.dataset.mode);
    savePreferences();
  });
  ["#pitch", "#indexRate", "#protect", "#rmsMix"].forEach((selector) => {
    $(selector).addEventListener("input", () => {
      updateSliderLabels();
      rememberModelParams();
    });
  });
  $("#f0Method").addEventListener("change", savePreferences);
  ["#segmentSeconds", "#segmentAction"].forEach((selector) => {
    $(selector).addEventListener("change", () => {
      updateSegmentHint();
      savePreferences();
    });
  });
  $("#modelSelect").addEventListener("change", () => {
    updateActiveModelInfo();
    applyModelParams(currentModelId(), true);
    savePreferences();
  });
  $("#clarityPreset").addEventListener("click", () => {
    $("#indexRate").value = "0.5";
    $("#protect").value = "0.5";
    $("#rmsMix").value = "0.5";
    updateSliderLabels();
    rememberModelParams();
    toast("已应用清晰优先参数：索引 0.50 / 保护 0.50 / RMS 0.50");
  });
  $("#resetParams").addEventListener("click", () => {
    forgetModelParams();
    applyModelParams(currentModelId());
    $("#f0Method").value = state.system?.runtime?.assets?.rmvpe?.ready
      ? DEFAULTS.f0Method
      : "yin";
    savePreferences();
    toast("已恢复该模型的推荐参数");
  });
  $("#modelDetailsBtn").addEventListener("click", () => {
    activateTab("settings");
    openSettingsSection("models");
  });
}

/* Enhancement switches of the offline pipeline. The values come from the
   backend so the page and the engine never disagree about the defaults. */
const ENHANCEMENT_FIELDS = {
  f0_min: "#cvF0Min",
  f0_max: "#cvF0Max",
  index_smoothing: "#cvIndexSmooth",
  clear_protect: "#cvClearProtect",
};

const ENHANCEMENT_SWITCHES = {
  f0_clip: "#cvF0Clip",
  octave_protect: "#cvOctave",
  post_chain: "#cvPostChain",
  loudness_normalize: "#cvLoudness",
};

function applyEnhancements(config) {
  if (!config) return;
  for (const [key, selector] of Object.entries(ENHANCEMENT_FIELDS)) {
    const node = $(selector);
    if (node && config[key] !== undefined) node.value = String(config[key]);
  }
  for (const [key, selector] of Object.entries(ENHANCEMENT_SWITCHES)) {
    const node = $(selector);
    if (node && config[key] !== undefined) node.value = config[key] ? "1" : "0";
  }
}

/** Fill the separation backend picker from the backend metadata. */
export async function loadSeparationBackends() {
  try {
    const info = await api("/api/separate/backends");
    const select = $("#cvSeparationBackend");
    if (!select) return;
    const backends = info.backends || {};
    const recommended = info.recommended;
    const best = info.best;
    select.innerHTML = Object.entries(backends)
      .map(([key, meta]) => {
        const tags = [];
        if (key === recommended) tags.push("推荐");
        if (key === best) tags.push("最优");
        const label = `${meta.label}${tags.length ? `（${tags.join(" · ")}）` : ""}`;
        const disabled = meta.available ? "" : " disabled";
        const hint = meta.available
          ? `${meta.note}${meta.sdr ? ` · 人声 SDR ${meta.sdr}` : ""}`
          : `${meta.note} · ${meta.reason || "当前不可用"}`;
        return `<option value="${key}"${disabled}>${escapeHtml(label)}</option>`;
      })
      .join("");
    for (const option of select.options) {
      const meta = backends[option.value];
      if (meta) option.title = `${meta.note}${meta.sdr ? ` · SDR ${meta.sdr}` : ""}`;
    }
    if (recommended && backends[recommended]?.available) select.value = recommended;
  } catch (error) {
    /* keep the default option */
  }
}

export async function loadConvertRecommended() {
  try {
    const info = await api("/api/convert/recommended");
    const config = info.recommended || info;
    state.convertRecommended = config;
    // The beginner profile always uses the recommended enhancement set.
    if (document.documentElement.dataset.level !== "expert") {
      applyEnhancements(config);
    }
  } catch (error) {
    /* keep the markup defaults */
  }
}

export function initConvertTab() {
  drawPlaceholder($("#inputWave"), "#38bdf8");
  restorePreferences();
  loadConvertRecommended();
  loadSeparationBackends();
}
