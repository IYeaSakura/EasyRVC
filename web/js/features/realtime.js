/* Realtime voice changer page.

   The backend streams with context + look-ahead + SOLA (see app/realtime/).
   This module only collects knobs, starts the session and renders telemetry —
   no audio ever passes through JavaScript. */

import { api } from "../core/api.js";
import { $, $$, escapeHtml } from "../core/dom.js";
import { deviceLabel } from "../core/format.js";
import { state } from "../core/state.js";
import { toast } from "../core/toast.js";
import { modelRecommended } from "./models.js";

const PRESETS = {
  low: { chunk_ms: 200, context_ms: 600, lookahead_ms: 96 },
  balanced: { chunk_ms: 320, context_ms: 1000, lookahead_ms: 160 },
  stable: { chunk_ms: 384, context_ms: 1600, lookahead_ms: 320 },
};

function levelPercent(level) {
  const value = Math.max(0, Number(level) || 0);
  if (value <= 0.0005) return 0;
  const db = 20 * Math.log10(value);
  return Math.max(0, Math.min(100, ((db + 60) / 60) * 100));
}

function levelDb(level) {
  const value = Math.max(0, Number(level) || 0);
  if (value <= 0.0005) return "—";
  return `${(20 * Math.log10(value)).toFixed(0)} dB`;
}

/* Mapping between the API payload and the form controls. Every switch of
   the algorithmic enhancements lives here, so the beginner profile and the
   expert profile share one source of truth. */
const FIELD_MAP = {
  chunk_ms: "#rtChunk",
  context_ms: "#rtContext",
  lookahead_ms: "#rtLookahead",
  crossfade_ms: "#rtCrossfade",
  sola_search_ms: "#rtSola",
  sola_tilt: "#rtSolaTilt",
  pad_s: "#rtPad",
  gate_db: "#rtGate",
  gate_margin_db: "#rtGateMargin",
  target_dbfs: "#rtTargetDb",
  f0_min: "#rtF0Min",
  f0_max: "#rtF0Max",
  index_smoothing: "#rtIndexSmooth",
  clear_protect: "#rtClearProtect",
  stateful_filter: "#rtStatefulFilter",
  loudness_normalize: "#rtLoudness",
  gate_adaptive: "#rtGateAdaptive",
  f0_clip: "#rtF0Clip",
  octave_protect: "#rtOctave",
  post_chain: "#rtPostChain",
  post_compressor: "#rtPostComp",
  post_de_ess: "#rtPostDeEss",
  f0_method: "#rtF0Method",
};

const SWITCH_KEYS = new Set([
  "stateful_filter",
  "loudness_normalize",
  "gate_adaptive",
  "f0_clip",
  "octave_protect",
  "post_chain",
  "post_compressor",
  "post_de_ess",
]);

function writeField(key, value) {
  const selector = FIELD_MAP[key];
  const node = selector ? $(selector) : null;
  if (!node) return;
  if (SWITCH_KEYS.has(key)) {
    node.value = value ? "1" : "0";
    return;
  }
  if (key === "pad_s") {
    node.value = String(Math.round(Number(value) * 1000));
    return;
  }
  node.value = String(value);
}

/** Push a configuration object into the form. */
export function applyRealtimeConfig(config) {
  if (!config) return;
  for (const [key, value] of Object.entries(config)) {
    if (key in FIELD_MAP) writeField(key, value);
  }
  const preset = $("#rtPresetSeg .seg.is-active");
  if (preset && config.preset) {
    // The preset buttons only carry chunk/context/look-ahead.
    applyPresetInputs(config.preset);
  }
  syncSliderOutputs();
}

/** Human readable summary of the recommended profile. */
function describeRecommended(config) {
  const items = [
    ["分块 / 前视", `${config.chunk_ms} / ${config.lookahead_ms} ms`],
    ["滤波与响度", config.stateful_filter ? "有状态滤波 · 响度归一化" : "仅离线滤波"],
    ["F0", `${config.f0_min}–${config.f0_max} Hz${config.octave_protect ? " · 倍频保护" : ""}`],
    ["检索平滑", `${config.index_smoothing}`],
    ["输出后处理", config.post_chain ? "高通 · 压缩 · 去齿" : "关闭"],
  ];
  return items.map(([key, value]) => `<div><span>${key}</span><strong>${value}</strong></div>`).join("");
}

export async function loadRealtimeRecommended() {
  try {
    const info = await api("/api/realtime/recommended");
    const config = info.recommended || info;
    state.realtimeRecommended = config;
    const label = $("#rtRecommendState");
    if (label) label.textContent = "后端推荐";
    const summary = $("#rtRecommendSummary");
    if (summary) summary.innerHTML = describeRecommended(config);
    // The beginner profile always starts from the recommended values.
    if (document.documentElement.dataset.level !== "expert") {
      applyRealtimeConfig(config);
    }
  } catch (error) {
    const label = $("#rtRecommendState");
    if (label) label.textContent = "读取失败";
  }
}

export async function loadRealtimeDevices() {
  try {
    const info = await api("/api/realtime/devices");
    const input = $("#rtInput");
    const output = $("#rtOutput");
    if (!input || !output) return;
    if (!info.available) {
      $("#rtDeviceState").textContent = "音频设备不可用";
      input.innerHTML = "<option value='-1'>无输入设备</option>";
      output.innerHTML = "<option value='-1'>无输出设备</option>";
      return;
    }
    const options = (list, fallback) =>
      list
        .map((d) => {
          const extra = d.variant_count > 1 ? ` (+${d.variant_count - 1})` : "";
          const apis = (d.variants || []).map((v) => v.hostapi);
          const risky = apis.some((a) => String(a).includes("WDM-KS")) && !apis.some((a) => !String(a).includes("WDM-KS"));
          const title = `${apis.join(" / ")}${risky ? " · 建议改用 WASAPI / MME 接口" : ""}`;
          const rate = d.default_samplerate
            ? `${(d.default_samplerate / 1000).toFixed(1).replace(/\.0$/, "")} kHz · `
            : "";
          return `<option value="${d.index}" title="${escapeHtml(title)}" ${d.index === fallback ? "selected" : ""}>${escapeHtml(d.name)} · ${rate}${escapeHtml(d.hostapi)}${extra}</option>`;
        })
        .join("") || fallback;
    input.innerHTML = options(info.inputs, "<option value='-1'>无输入设备</option>");
    output.innerHTML = options(info.outputs, "<option value='-1'>无输出设备</option>");
    const raw = info.raw_input_count || 0;
    const rawOut = info.raw_output_count || 0;
    $("#rtDeviceState").textContent =
      raw || rawOut
        ? `去重 ${info.inputs.length}/${info.outputs.length} · 原始 ${raw}/${rawOut}`
        : `已检测 ${info.inputs.length}/${info.outputs.length}`;
  } catch (error) {
    const label = $("#rtDeviceState");
    if (label) label.textContent = "检测失败";
    toast(error.message, "error");
  }
}

export function applyRealtimePreset() {
  const modelId = $("#rtModel")?.value || "feiyu";
  const preset = modelRecommended(modelId);
  if ($("#rtPitch")) $("#rtPitch").value = String(preset.pitch);
  if ($("#rtIndex")) $("#rtIndex").value = String(preset.indexRate);
  if ($("#rtProtect")) $("#rtProtect").value = String(preset.protect);
  syncSliderOutputs();
}

function syncSliderOutputs() {
  if ($("#rtPitchValue")) $("#rtPitchValue").textContent = $("#rtPitch").value;
  if ($("#rtIndexValue"))
    $("#rtIndexValue").textContent = Number($("#rtIndex").value).toFixed(2);
  if ($("#rtProtectValue"))
    $("#rtProtectValue").textContent = Number($("#rtProtect").value).toFixed(2);
  if ($("#rtMonitorValue"))
    $("#rtMonitorValue").textContent = Number($("#rtMonitor").value).toFixed(2);
}

function applyPresetInputs(name) {
  const preset = PRESETS[name] || PRESETS.balanced;
  for (const [key, value] of Object.entries(preset)) {
    const input = $(`#rt${key === "chunk_ms" ? "Chunk" : key === "context_ms" ? "Context" : "Lookahead"}`);
    if (input) input.value = String(value);
  }
}

function collectPayload() {
  const preset = $("#rtPresetSeg .seg.is-active")?.dataset.preset || "balanced";
  const number = (id, fallback) => {
    const value = Number($(id)?.value);
    return Number.isFinite(value) ? value : fallback;
  };
  return {
    preset,
    model_id: $("#rtModel").value || "feiyu",
    device: $("#rtDeviceSeg .seg.is-active")?.dataset.device || "gpu",
    f0_device: $("#rtF0Seg .seg.is-active")?.dataset.f0 || "cpu",
    input_device: Number($("#rtInput").value),
    output_device: Number($("#rtOutput").value),
    chunk_ms: number("#rtChunk", 320),
    context_ms: number("#rtContext", 1000),
    lookahead_ms: number("#rtLookahead", 160),
    crossfade_ms: number("#rtCrossfade", 48),
    sola_search_ms: number("#rtSola", 20),
    gate_db: number("#rtGate", -50),
    monitor_gain: number("#rtMonitor", 1),
    pitch: number("#rtPitch", 0),
    index_rate: number("#rtIndex", 0),
    protect: number("#rtProtect", 0.33),
    rms_mix: 1.0,
    f0_min: number("#rtF0Min", 55),
    f0_max: number("#rtF0Max", 1100),
    index_smoothing: number("#rtIndexSmooth", 0.75),
    target_dbfs: number("#rtTargetDb", -20),
    pad_s: number("#rtPad", 80) / 1000,
    octave_protect: $("#rtOctave")?.value !== "0",
    clear_protect: number("#rtClearProtect", 0),
    gate_margin_db: number("#rtGateMargin", 12),
    gate_adaptive: $("#rtGateAdaptive")?.value !== "0",
    post_chain: $("#rtPostChain")?.value !== "0",
    post_compressor: $("#rtPostComp")?.value !== "0",
    post_de_ess: $("#rtPostDeEss")?.value !== "0",
    stateful_filter: $("#rtStatefulFilter")?.value !== "0",
    loudness_normalize: $("#rtLoudness")?.value !== "0",
    f0_clip: $("#rtF0Clip")?.value !== "0",
    sola_tilt: number("#rtSolaTilt", 0.02),
    f0_method: $("#rtF0Method")?.value || "rmvpe",
  };
}

async function startRealtime() {
  if (state.realtimeRunning) return;
  const payload = collectPayload();
  if (!Number.isInteger(payload.input_device) || payload.input_device < 0) {
    toast("请选择麦克风输入设备", "error");
    return;
  }
  if (!Number.isInteger(payload.output_device) || payload.output_device < 0) {
    toast("请选择耳返输出设备", "error");
    return;
  }
  $("#rtStart").disabled = true;
  $("#rtLiveLabel").textContent = "正在加载模型 / 打开设备…";
  try {
    const result = await api("/api/realtime/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.realtimeRunning = true;
    $("#rtStop").disabled = false;
    $("#rtState").textContent = "LIVE";
    $("#rtLiveLabel").textContent = "LIVE · 戴耳机试听";
    renderRealtime(result.status || result);
    state.realtimeTimer = setInterval(pollRealtime, 500);
    toast("变声器已启动，请戴耳机", "success");
  } catch (error) {
    $("#rtStart").disabled = false;
    $("#rtState").textContent = "ERROR";
    $("#rtLiveLabel").textContent = "启动失败";
    toast(error.message, "error");
  }
}

async function pollRealtime() {
  try {
    const status = await api("/api/realtime/status");
    renderRealtime(status);
    if (!status.running) {
      stopRealtimeUI();
      if (status.error) toast(status.error, "error");
    }
  } catch {
    stopRealtimeUI();
  }
}

function rateLabel(rate) {
  const hz = Number(rate) || 0;
  return hz ? `${(hz / 1000).toFixed(1).replace(/\.0$/, "")}k` : "—";
}

function renderRealtime(status) {
  if (!status) return;
  const inPct = levelPercent(status.in_level);
  const outPct = levelPercent(status.out_level);
  $("#rtInLevel").style.width = `${inPct}%`;
  $("#rtOutLevel").style.width = `${outPct}%`;
  $("#rtInDb").textContent = levelDb(status.in_level);
  $("#rtOutDb").textContent = levelDb(status.out_level);
  $("#rtState").textContent = status.running ? "LIVE" : "IDLE";

  const stats = [
    ["端到端延迟", `${status.latency_ms ?? "—"} ms`],
    ["推理", `${status.infer_ms ?? "—"} / ${status.infer_max_ms ?? "—"} ms`],
    [
      "采样率",
      status.input_rate
        ? `${rateLabel(status.input_rate)} → ${rateLabel(status.output_rate)}${status.resampling ? " · 重采样" : ""}`
        : "—",
    ],
    ["队列", `${status.queue_depth ?? 0} 块`],
    [
      "F0 范围",
      status.f0_min ? `${status.f0_min}–${status.f0_max} Hz${status.octave_protect ? " · 倍频保护" : ""}` : "—",
    ],
    ["输入增益", `${Number(status.input_gain ?? 1).toFixed(2)}×`],
    [
      "噪声门",
      status.gate_threshold_db
        ? `${status.gate_threshold_db} dB（底噪 ${status.noise_floor_db} dB）`
        : "—",
    ],
    ["接缝相关度", status.sola_score ? `${status.sola_score}` : "—"],
    ["已处理", `${status.chunks ?? 0} 块`],
    ["欠载", status.underruns ?? 0],
    ["溢出丢块", status.overruns ?? 0],
    ["静音跳过", status.muted_chunks ?? 0],
    ["SOLA 偏移", `${status.sola_offset_ms ?? 0} ms`],
    [
      "设备",
      `${deviceLabel(status.device)} · F0 ${String(status.f0_method || "").toUpperCase()}`,
    ],
    [
      "接口",
      status.input_name
        ? `${status.input_name} → ${status.output_name}${status.used_default_devices ? " · 已回退默认设备" : ""}`
        : "—",
    ],
  ];
  $("#rtStats").innerHTML = stats
    .map(([key, value]) => `<div><span>${key}</span><strong>${value}</strong></div>`)
    .join("");
}

async function stopRealtime() {
  try {
    await api("/api/realtime/stop", { method: "POST" });
  } catch {
    /* ignore */
  }
  stopRealtimeUI();
}

function stopRealtimeUI() {
  state.realtimeRunning = false;
  if ($("#rtStart")) $("#rtStart").disabled = false;
  if ($("#rtStop")) $("#rtStop").disabled = true;
  if ($("#rtState")) $("#rtState").textContent = "IDLE";
  if ($("#rtLiveLabel")) $("#rtLiveLabel").textContent = "已停止";
  for (const id of ["#rtInLevel", "#rtOutLevel"]) {
    const bar = $(id);
    if (bar) bar.style.width = "0%";
  }
  if (state.realtimeTimer) clearInterval(state.realtimeTimer);
  state.realtimeTimer = null;
}

export function bindRealtime() {
  if (!$("#rtStart")) return;
  $("#rtModel")?.addEventListener("change", applyRealtimePreset);
  for (const id of ["#rtPitch", "#rtIndex", "#rtProtect", "#rtMonitor"]) {
    $(id)?.addEventListener("input", syncSliderOutputs);
  }
  $("#rtPresetSeg")?.addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (!button) return;
    $$("#rtPresetSeg .seg").forEach((seg) =>
      seg.classList.toggle("is-active", seg === button),
    );
    applyPresetInputs(button.dataset.preset);
  });
  $("#rtDeviceSeg")?.addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (!button) return;
    $$("#rtDeviceSeg .seg").forEach((seg) =>
      seg.classList.toggle("is-active", seg === button),
    );
    const gpuF0 = $('#rtF0Seg [data-f0="gpu"]');
    if (gpuF0) {
      gpuF0.disabled = button.dataset.device === "cpu" || !state.system?.runtime?.gpu?.available;
    }
    if (button.dataset.device === "cpu") {
      $$("#rtF0Seg .seg").forEach((seg) =>
        seg.classList.toggle("is-active", seg.dataset.f0 === "cpu"),
      );
    }
  });
  $("#rtF0Seg")?.addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (!button || button.disabled) return;
    $$("#rtF0Seg .seg").forEach((seg) =>
      seg.classList.toggle("is-active", seg === button),
    );
  });
  $("#rtApplyRecommended")?.addEventListener("click", () => {
    const config = state.realtimeRecommended;
    if (!config) {
      toast("推荐配置尚未载入", "error");
      return;
    }
    applyRealtimeConfig(config);
    toast("已应用推荐配置", "success");
  });
  // Switching to the beginner profile restores the recommended values so a
  // half-finished experiment never leaks into the default experience.
  document.addEventListener("easyrvc:level", (event) => {
    if (event.detail?.level !== "basic" || !state.realtimeRecommended) return;
    applyRealtimeConfig(state.realtimeRecommended);
    toast("已切到新手模式：套用推荐配置", "success");
  });
  $("#rtStart").addEventListener("click", startRealtime);
  $("#rtStop").addEventListener("click", stopRealtime);
  $("#rtDocs")?.addEventListener("click", () => {
    window.open("/learning.html#realtime", "_blank");
  });
  syncSliderOutputs();
}
