/* Realtime voice changer.

   TODO(realtime): 变声器质量未达标，当前从 UI 移除。后端 app/realtime.py 仍保留
   作实验代码；重新设计分块/上下文/延迟后再接入，不要直接恢复 UI。 */

import { api } from "../core/api.js";
import { $, $$, escapeHtml } from "../core/dom.js";
import { deviceLabel } from "../core/format.js";
import { state } from "../core/state.js";
import { toast } from "../core/toast.js";
import { modelRecommended } from "./models.js";

export async function loadRealtimeDevices() {
  try {
    const info = await api("/api/realtime/devices");
    const input = $("#rtInput");
    const output = $("#rtOutput");
    if (!info.available) {
      $("#rtDeviceState").textContent = "音频设备不可用";
      return;
    }
    input.innerHTML =
      info.inputs
        .map(
          (d) =>
            `<option value="${d.index}" ${d.index === info.default_input ? "selected" : ""}>${escapeHtml(d.name)} · ${escapeHtml(d.hostapi)}</option>`,
        )
        .join("") || "<option>无输入设备</option>";
    output.innerHTML =
      info.outputs
        .map(
          (d) =>
            `<option value="${d.index}" ${d.index === info.default_output ? "selected" : ""}>${escapeHtml(d.name)} · ${escapeHtml(d.hostapi)}</option>`,
        )
        .join("") || "<option>无输出设备</option>";
    $("#rtDeviceState").textContent = "已检测";
  } catch (error) {
    $("#rtDeviceState").textContent = "检测失败";
    toast(error.message, "error");
  }
}

export function applyRealtimePreset() {
  const preset = modelRecommended($("#rtModel").value || "feiyu");
  $("#rtPitch").value = String(preset.pitch);
  $("#rtIndex").value = String(preset.indexRate);
  $("#rtProtect").value = String(preset.protect);
  $("#rtPitchValue").textContent = $("#rtPitch").value;
  $("#rtIndexValue").textContent = Number($("#rtIndex").value).toFixed(2);
  $("#rtProtectValue").textContent = Number($("#rtProtect").value).toFixed(2);
}

async function startRealtime() {
  if (state.realtimeRunning) return;
  const input = Number($("#rtInput").value);
  const output = Number($("#rtOutput").value);
  if (!Number.isInteger(input) || !Number.isInteger(output)) {
    toast("请选择麦克风和耳返输出设备", "error");
    return;
  }
  $("#rtStart").disabled = true;
  $("#rtLiveLabel").textContent = "正在加载模型 / 打开设备…";
  try {
    const payload = {
      device: $('#rtDeviceSeg .seg.is-active')?.dataset.device || "cpu",
      f0_device: $('#rtF0Seg .seg.is-active')?.dataset.f0 || "cpu",
      input_device: input,
      output_device: output,
      chunk_ms: Number($("#rtChunk").value),
      monitor_gain: Number($("#rtMonitor").value),
      pitch: Number($("#rtPitch").value),
      index_rate: Number($("#rtIndex").value),
      protect: Number($("#rtProtect").value),
      rms_mix: 1.0,
      model_id: $("#rtModel").value || "feiyu",
    };
    const status = await api("/api/realtime/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.realtimeRunning = true;
    $("#rtStop").disabled = false;
    $("#rtOrb").classList.add("is-live");
    $("#rtLiveLabel").textContent = "LIVE · 戴耳机试听";
    updateRealtime(status.status || status);
    state.realtimeTimer = setInterval(pollRealtime, 500);
    toast("变声器已启动，请戴耳机", "success");
  } catch (error) {
    $("#rtStart").disabled = false;
    $("#rtLiveLabel").textContent = "启动失败";
    toast(error.message, "error");
  }
}

async function pollRealtime() {
  try {
    const status = await api("/api/realtime/status");
    updateRealtime(status);
    if (!status.running) {
      stopRealtimeUI();
      if (status.error) toast(status.error, "error");
    }
  } catch {
    stopRealtimeUI();
  }
}

function updateRealtime(status) {
  if (!status) return;
  const inLevel = Math.min(100, Number(status.in_level || 0) * 300);
  const outLevel = Math.min(100, Number(status.out_level || 0) * 300);
  $("#rtInLevel").style.width = `${inLevel}%`;
  $("#rtOutLevel").style.width = `${outLevel}%`;
  $("#rtState").textContent = status.running ? "LIVE" : "IDLE";
  const stats = [
    ["延迟", `${status.latency_ms || "—"} ms`],
    ["推理帧", status.chunks ?? "—"],
    ["欠载", status.underruns ?? "—"],
    ["设备", `${deviceLabel(status.device)} · F0 ${String(status.f0_device || "").toUpperCase()}`],
  ];
  $("#rtStats").innerHTML = stats.map(([k, v]) => `<div><span>${k}</span><strong>${v}</strong></div>`).join("");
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
  $("#rtStart").disabled = false;
  $("#rtStop").disabled = true;
  $("#rtOrb").classList.remove("is-live");
  $("#rtLiveLabel").textContent = "已停止";
  $("#rtInLevel").style.width = "0%";
  $("#rtOutLevel").style.width = "0%";
  if (state.realtimeTimer) clearInterval(state.realtimeTimer);
  state.realtimeTimer = null;
}

export function bindRealtime() {
  if (!$("#rtStart")) return; // UI removed; see TODO above.
  $("#rtModel").addEventListener("change", applyRealtimePreset);
  $("#rtPitch").addEventListener("input", () => {
    $("#rtPitchValue").textContent = $("#rtPitch").value;
  });
  $("#rtIndex").addEventListener("input", () => {
    $("#rtIndexValue").textContent = Number($("#rtIndex").value).toFixed(2);
  });
  $("#rtProtect").addEventListener("input", () => {
    $("#rtProtectValue").textContent = Number($("#rtProtect").value).toFixed(2);
  });
  $("#rtDeviceSeg").addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (!button) return;
    $$("#rtDeviceSeg .seg").forEach((seg) => seg.classList.toggle("is-active", seg === button));
    const gpu = $('#rtF0Seg [data-f0="gpu"]');
    if (gpu) {
      gpu.disabled = button.dataset.device === "cpu" || !state.system?.runtime?.gpu?.available;
    }
    if (button.dataset.device === "cpu") {
      $$("#rtF0Seg .seg").forEach((seg) =>
        seg.classList.toggle("is-active", seg.dataset.f0 === "cpu"),
      );
    }
  });
  $("#rtF0Seg").addEventListener("click", (event) => {
    const button = event.target.closest(".seg");
    if (!button || button.disabled) return;
    $$("#rtF0Seg .seg").forEach((seg) => seg.classList.toggle("is-active", seg === button));
  });
  $("#rtStart").addEventListener("click", startRealtime);
  $("#rtStop").addEventListener("click", stopRealtime);
}
