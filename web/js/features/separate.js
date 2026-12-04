/* The separation tab: Demucs stems without an RVC pass. */

import { api } from "../core/api.js";
import { $, $$, on } from "../core/dom.js";
import { fmt } from "../core/format.js";
import { state } from "../core/state.js";
import { toast } from "../core/toast.js";
import {
  clearCanvas,
  drawFromArrayBuffer,
  validateAudioFile,
} from "../core/waveform.js";
import { currentDevice } from "./controls.js";

const POLL_MS = 900;

export function sepDevice() {
  return $('#sepDeviceSeg .seg.is-active')?.dataset.device || currentDevice();
}

async function handleSepFile(file) {
  const problem = validateAudioFile(file);
  if (problem) {
    toast(problem, "error");
    return;
  }
  clearSepFile(false);
  state.sepFile = file;
  state.sepUrl = URL.createObjectURL(file);
  $("#sepDropzone").hidden = true;
  $("#sepFileCard").hidden = false;
  $("#sepFileName").textContent = file.name;
  $("#sepFileSub").textContent = `${fmt.bytes(file.size)} · 读取中…`;
  const audio = $("#sepInputAudio");
  audio.src = state.sepUrl;
  audio.load();
  const decoded = await drawFromArrayBuffer(await file.arrayBuffer(), $("#sepInputWave"), "#38bdf8");
  $("#sepFileSub").textContent = decoded
    ? `${fmt.sec(decoded.duration, 1)} · ${fmt.bytes(file.size)} · ${file.type || "audio"}`
    : `${fmt.bytes(file.size)} · 浏览器无法预览`;
}

export function clearSepFile(showDrop = true) {
  if (state.sepUrl) URL.revokeObjectURL(state.sepUrl);
  state.sepFile = null;
  state.sepUrl = null;
  if (showDrop) {
    $("#sepDropzone").hidden = false;
    $("#sepFileCard").hidden = true;
    clearCanvas($("#sepInputWave"));
  }
}

export async function startSeparation() {
  if (state.sepBusy) return;
  if (!state.sepFile) {
    toast("请先选择歌曲", "error");
    return;
  }
  state.sepBusy = true;
  $("#sepBtn").disabled = true;
  $("#sepEmpty").hidden = true;
  $("#sepResult").hidden = true;
  $("#sepProgress").hidden = false;
  $("#sepStatusLabel").textContent = "RUNNING";
  $("#sepStage").textContent = "正在分离…";
  $("#sepFill").style.width = "2%";
  try {
    const form = new FormData();
    form.append("file", state.sepFile);
    form.append("device", sepDevice());
    const payload = await api("/api/separate", { method: "POST", body: form });
    state.sepJob = payload.job;
    while (state.sepJob && !["done", "failed", "cancelled"].includes(state.sepJob.status)) {
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
      state.sepJob = await api(`/api/jobs/${state.sepJob.id}`);
      const progress = Number(state.sepJob.progress || 0);
      $("#sepFill").style.width = `${Math.max(2, progress * 100)}%`;
      $("#sepPercent").textContent = fmt.pct(progress);
      $("#sepStage").textContent = state.sepJob.stage || "分离中…";
    }
    if (state.sepJob.status === "done") {
      renderSeparation(state.sepJob);
      toast("人声与伴奏已分离", "success");
    } else {
      throw new Error(state.sepJob.error || "分离失败");
    }
  } catch (error) {
    $("#sepEmpty").hidden = false;
    $("#sepProgress").hidden = true;
    $("#sepStatusLabel").textContent = "ERROR";
    toast(error.message, "error");
  } finally {
    state.sepBusy = false;
    $("#sepBtn").disabled = false;
  }
}

function renderSeparation(job) {
  $("#sepProgress").hidden = true;
  $("#sepResult").hidden = false;
  $("#sepStatusLabel").textContent = "DONE";
  const stems = job.stems || [];
  const vocals = stems.find((stem) => stem.name === "vocals");
  const accompaniment = stems.find((stem) => stem.name === "accompaniment");
  const vocalUrl = vocals?.url || `/api/jobs/${job.id}/stems/vocals`;
  const accompanimentUrl = accompaniment?.url || `/api/jobs/${job.id}/stems/accompaniment`;
  $("#sepVocalsAudio").src = vocalUrl;
  $("#sepAccompanimentAudio").src = accompanimentUrl;
  $("#sepDownloadVocals").href = vocalUrl;
  $("#sepDownloadAccompaniment").href = accompanimentUrl;
  const metrics = job.metrics || {};
  $("#sepMetrics").innerHTML = [
    ["分离耗时", fmt.sec(metrics.separation_s, 1)],
    ["音频时长", fmt.sec(metrics.audio_duration_s, 1)],
    ["RTF", fmt.rtf(metrics.rtf)],
    ["采样率", `${metrics.output_sr || 44100} Hz`],
  ]
    .map(([label, value]) => `<div class="metric"><span>${label}</span><strong>${value}</strong></div>`)
    .join("");
}

export function bindSeparation() {
  const drop = $("#sepDropzone");
  const input = $("#sepFileInput");
  if (!drop || !input) return;
  drop.addEventListener("click", () => input.click());
  drop.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      input.click();
    }
  });
  ["dragenter", "dragover"].forEach((name) =>
    drop.addEventListener(name, (event) => {
      event.preventDefault();
      drop.classList.add("is-drag");
    }),
  );
  ["dragleave", "drop"].forEach((name) =>
    drop.addEventListener(name, (event) => {
      event.preventDefault();
      drop.classList.remove("is-drag");
    }),
  );
  drop.addEventListener("drop", (event) => {
    const file = event.dataTransfer?.files?.[0];
    if (file) handleSepFile(file);
  });
  input.addEventListener("change", () => {
    if (input.files?.[0]) handleSepFile(input.files[0]);
    input.value = "";
  });
  on("#sepRemove", "click", clearSepFile);
  $$("#sepDeviceSeg .seg").forEach((seg) =>
    seg.addEventListener("click", () => {
      if (seg.disabled) return;
      $$("#sepDeviceSeg .seg").forEach((item) =>
        item.classList.toggle("is-active", item === seg),
      );
    }),
  );
  on("#sepBtn", "click", startSeparation);
}
