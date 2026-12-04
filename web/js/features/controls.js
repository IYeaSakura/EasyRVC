/* Conversion controls: device / F0 / mode segments and parameter labels.

   These helpers only touch the DOM. Persisting the choice is the caller's job
   (see features/prefs.js) so that programmatic resets never overwrite what the
   user saved. */

import { $, $$, activeValue, selectSegments } from "../core/dom.js";
import { state } from "../core/state.js";

export function currentDevice() {
  return activeValue("#deviceSeg", "device") || "cpu";
}

export function currentF0() {
  return activeValue("#f0Seg", "f0") || "cpu";
}

export function setDevice(device) {
  selectSegments("#deviceSeg", "device", device);
  updateF0Buttons();
}

export function setF0(f0) {
  selectSegments("#f0Seg", "f0", f0);
}

export function updateF0Buttons() {
  const cpu = currentDevice() === "cpu";
  const gpuAvailable = Boolean(state.system?.runtime?.gpu?.available);
  const gpuButton = $('#f0Seg [data-f0="gpu"]');
  if (gpuButton) {
    gpuButton.disabled = cpu || !gpuAvailable;
    gpuButton.title = cpu
      ? "主设备为 CPU 时 F0 也在 CPU"
      : !gpuAvailable
        ? "CUDA 不可用"
        : "F0 在 GPU 上运行";
  }
  if (cpu && currentF0() === "gpu") setF0("cpu");
}

export function setMode(mode) {
  const separationReady = state.system?.separation?.ready;
  const next = mode === "song" && state.system && !separationReady ? "vocal" : mode;
  state.keepAccompaniment = next !== "vocal";
  selectSegments("#modeSeg", "mode", state.keepAccompaniment ? "song" : "vocal");
  const hint = $("#modeHint");
  if (hint) {
    if (state.keepAccompaniment) {
      hint.textContent = separationReady
        ? "Demucs 分离人声与伴奏，转换后自动混回原伴奏。"
        : "Demucs 人声分离未就绪；请先下载分离模型，或切换为纯人声。";
    } else {
      hint.textContent = "直接把输入当作干声转换；已有伴奏的歌曲会丢失 BGM。";
    }
  }
}

export function updateSegmentHint() {
  const seconds = Number($("#segmentSeconds").value || 0);
  const runs = $("#runs");
  if (seconds > 0) {
    runs.value = "1";
    runs.disabled = true;
    runs.title = "分段模式固定 1 次运行，避免重复处理所有分段";
    $("#segmentHint").textContent = `每段约 ${seconds}s；优先在低能量处切开，逐段 RVC 后按时间轴合并。`;
  } else {
    runs.disabled = false;
    runs.title = "";
    $("#segmentHint").textContent =
      "长音频会优先在低能量处切开，逐段转换后合并；可选同时保留每段文件。";
  }
}

export function updateSliderLabels() {
  $("#pitchValue").textContent = $("#pitch").value;
  $("#indexRateValue").textContent = Number($("#indexRate").value).toFixed(2);
  $("#protectValue").textContent = Number($("#protect").value).toFixed(2);
  $("#rmsMixValue").textContent = Number($("#rmsMix").value).toFixed(2);
}

export function readParams() {
  return {
    pitch: $("#pitch").value,
    index_rate: $("#indexRate").value,
    protect: $("#protect").value,
    rms_mix: $("#rmsMix").value,
    f0_method: $("#f0Method").value,
    runs: $("#runs").value,
    segment_seconds: $("#segmentSeconds").value,
    segment_action: $("#segmentAction").value,
  };
}

export function applySegments(selector, key, value) {
  if (!value) return;
  const button = $(`${selector} [data-${key}="${value}"]`);
  if (button && !button.disabled) selectSegments(selector, key, value);
}

export function disableGpuSegments() {
  $$("#rtDeviceSeg .seg").forEach((seg) => {
    if (seg.dataset.device === "gpu") seg.disabled = true;
  });
  $$("#rtF0Seg .seg").forEach((seg) => {
    if (seg.dataset.f0 === "gpu") seg.disabled = true;
  });
}
