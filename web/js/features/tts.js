/* The TTS tab: synthesize text, then run it through the RVC timbre. */

import { api } from "../core/api.js";
import { $, $$ } from "../core/dom.js";
import { deviceLabel, fmt } from "../core/format.js";
import { state } from "../core/state.js";
import { toast } from "../core/toast.js";
import { modelRecommended } from "./models.js";

const POLL_MS = 700;

export function loadTtsVoices() {
  const select = $("#ttsVoice");
  if (!select) return;
  const info = state.system?.tts;
  if (!info) return;
  if (select.options.length && select.dataset.loaded === "1") return;
  const voices = info.voices || [];
  select.innerHTML = voices
    .map((voice) => `<option value="${voice.id}">${voice.name}</option>`)
    .join("");
  select.dataset.loaded = "1";
  const edge = $("#ttsEngine option[value=edge]");
  const sapi = $("#ttsEngine option[value=sapi]");
  if (edge) edge.disabled = !info.edge;
  if (sapi) sapi.disabled = !info.sapi;
  if (!info.edge && info.sapi) $("#ttsEngine").value = "sapi";
}

export function setTtsDevice(device) {
  $$("#ttsDeviceSeg .seg").forEach((seg) =>
    seg.classList.toggle("is-active", seg.dataset.device === device),
  );
  const gpu = $('#ttsF0Seg [data-f0="gpu"]');
  const available = Boolean(state.system?.runtime?.gpu?.available);
  if (gpu) gpu.disabled = device === "cpu" || !available;
  if (device === "cpu") {
    $$("#ttsF0Seg .seg").forEach((seg) =>
      seg.classList.toggle("is-active", seg.dataset.f0 === "cpu"),
    );
  }
}

async function startTts() {
  if (state.ttsBusy) return;
  const text = $("#ttsText").value.trim();
  if (!text) {
    toast("先输入要说的文字", "error");
    return;
  }
  if (!state.system?.models?.feiyu?.ready) {
    toast("模型未就绪", "error");
    return;
  }
  const form = new FormData();
  form.append("text", text);
  form.append("device", $('#ttsDeviceSeg .seg.is-active')?.dataset.device || "cpu");
  form.append("f0_device", $('#ttsF0Seg .seg.is-active')?.dataset.f0 || "cpu");
  const ttsModelId = $("#ttsModel").value || "feiyu";
  const preset = state.modelPrefs[ttsModelId] || modelRecommended(ttsModelId);
  form.append("pitch", $("#ttsPitch").value);
  form.append("index_rate", preset.indexRate);
  form.append("protect", preset.protect);
  form.append("rms_mix", preset.rmsMix);
  form.append("f0_method", state.system?.runtime?.assets?.rmvpe?.ready ? "rmvpe" : "yin");
  form.append("tts_engine", $("#ttsEngine").value);
  form.append("voice", $("#ttsVoice").value);
  form.append("model_id", ttsModelId);

  state.ttsBusy = true;
  $("#ttsBtn").disabled = true;
  $("#ttsEmpty").hidden = true;
  $("#ttsResult").hidden = true;
  $("#ttsProgress").hidden = false;
  $("#ttsFill").style.width = "4%";
  $("#ttsPercent").textContent = "4%";
  $("#ttsStage").textContent = "正在合成基础语音…";
  $("#ttsStatusLabel").textContent = "SYNTHESIZING";
  try {
    const payload = await api("/api/tts", { method: "POST", body: form });
    state.ttsJob = payload.job;
    $("#ttsFill").style.width = "12%";
    $("#ttsStage").textContent = "已合成，等待音色转换…";
    pollTts(payload.job.id);
  } catch (error) {
    resetTts();
    toast(error.message, "error");
  }
}

async function pollTts(jobId) {
  try {
    const job = await api(`/api/jobs/${jobId}`);
    state.ttsJob = job;
    const progress = Number(job.progress || 0);
    $("#ttsFill").style.width = `${Math.max(12, progress * 100)}%`;
    $("#ttsPercent").textContent = fmt.pct(progress);
    $("#ttsStage").textContent = job.stage || "转换中…";
    if (job.status === "done") {
      state.ttsBusy = false;
      $("#ttsBtn").disabled = false;
      $("#ttsProgress").hidden = true;
      renderTtsResult(job);
      toast("大肥鱼语音已生成", "success");
      return;
    }
    if (["failed", "cancelled", "interrupted"].includes(job.status)) {
      resetTts();
      toast(job.error || "TTS 转换失败", "error");
      return;
    }
    state.ttsTimer = setTimeout(() => pollTts(jobId), POLL_MS);
  } catch (error) {
    resetTts();
    toast(error.message, "error");
  }
}

function resetTts() {
  state.ttsBusy = false;
  $("#ttsBtn").disabled = false;
  $("#ttsProgress").hidden = true;
  $("#ttsEmpty").hidden = false;
  $("#ttsStatusLabel").textContent = "READY";
  if (state.ttsTimer) clearTimeout(state.ttsTimer);
}

function renderTtsResult(job) {
  const metrics = job.metrics || {};
  const url = job.audio_url || `/api/jobs/${job.id}/audio`;
  $("#ttsAudio").src = url;
  $("#ttsDownloadWav").href = url;
  $("#ttsDownloadMp3").href = `/api/jobs/${job.id}/audio?format=mp3`;
  const rows = [
    ["总耗时", fmt.sec(metrics.total_s ?? job.elapsed)],
    ["RTF", fmt.rtf(metrics.rtf)],
    ["音色推理", fmt.sec(metrics.inference_seconds, 2)],
    ["峰值显存", fmt.mb(metrics.peak_vram_mb)],
  ];
  $("#ttsMetrics").innerHTML = rows
    .map(([k, v]) => `<div class="metric"><span>${k}</span><strong>${v}</strong></div>`)
    .join("");
  const params = job.params || {};
  $("#ttsEcho").textContent = `${metrics.model_label || job.model_label || "Feiyu"} · ${params.tts_engine || "TTS"} · ${params.tts_voice || ""} · ${deviceLabel(metrics.device || job.device)} · ${params.tts_text || ""}`;
  $("#ttsResult").hidden = false;
  $("#ttsStatusLabel").textContent = "COMPLETE";
}

export function bindTts() {
  $("#ttsText").addEventListener("input", () => {
    $("#ttsCount").textContent = `${$("#ttsText").value.length} / 1200`;
  });
  $("#ttsPitch").addEventListener("input", () => {
    $("#ttsPitchValue").textContent = $("#ttsPitch").value;
  });
  $("#ttsDeviceSeg").addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (button) setTtsDevice(button.dataset.device);
  });
  $("#ttsF0Seg").addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (!button || button.disabled) return;
    $$("#ttsF0Seg .seg").forEach((seg) => seg.classList.toggle("is-active", seg === button));
  });
  $("#ttsEngine").addEventListener("change", loadTtsVoices);
  $("#ttsBtn").addEventListener("click", startTts);
}
