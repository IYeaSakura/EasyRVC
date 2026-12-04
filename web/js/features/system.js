/* System status: GPU pill, about panel, readiness banner. */

import { api } from "../core/api.js";
import { $, escapeHtml, on } from "../core/dom.js";
import { state } from "../core/state.js";
import { toast } from "../core/toast.js";
import { disableGpuSegments, setDevice, setMode, updateF0Buttons } from "./controls.js";
import { populateModelSelects, renderModelOptions, updateActiveModelInfo } from "./models.js";
import { restorePreferences } from "./prefs.js";
import { loadTtsVoices, setTtsDevice } from "./tts.js";

export async function loadSystem(showToast = false) {
  try {
    const system = await api("/api/system");
    state.system = system;
    state.models = Object.values(system.models || {});
    if ($("#aboutVersion")) $("#aboutVersion").textContent = `v${system.version || "1.0.0"}`;
    renderSystem();
    document.dispatchEvent(new CustomEvent("easyrvc:system"));
    if (showToast) toast("模型状态已刷新", "success");
    return system;
  } catch (error) {
    setGpuStatus("bad", "后端未连接");
    toast(error.message, "error");
    return null;
  }
}

function renderAboutRuntime(system) {
  const box = $("#aboutRuntime");
  if (!box) return;
  const runtime = system.runtime || {};
  const gpu = runtime.gpu || {};
  const stats = runtime.cuda_stats || {};
  const vram = Number(stats.vram_total_mb || 0);
  const device = gpu.available
    ? `${escapeHtml(gpu.name || "CUDA GPU")} · ${vram ? `${Math.round(vram)} MB 显存` : "显存未知"}`
    : `CPU only · ${runtime.cpu_count || "?"} 线程`;
  const cuda = gpu.available
    ? `CUDA ${escapeHtml(gpu.cuda || "?")} · compute ${escapeHtml(gpu.capability || "?")}`
    : "CUDA 不可用";
  const torch = `PyTorch ${escapeHtml(gpu.torch || "?")} · Python ${escapeHtml(runtime.python || "?")}`;
  const memory = runtime.memory_total_gb
    ? `${escapeHtml(runtime.platform || "")} · ${runtime.memory_total_gb} GB RAM`
    : escapeHtml(runtime.platform || "");
  box.innerHTML = `<p><strong>${device}</strong></p><p>${cuda} · ${torch}</p><p>${memory}${runtime.faiss?.ready ? ` · FAISS ${escapeHtml(runtime.faiss.version || "")}` : ""}</p><p>RVC：Applio vendor · ContentVec · RMVPE · HiFi-GAN</p><p>分离：Demucs htdemucs · TTS：Edge / Windows SAPI</p><p>数据：<code>data/</code> · 输出：<code>data/jobs/</code></p>`;
}

function setGpuStatus(kind, label) {
  const pill = $("#gpuStatus");
  pill.classList.remove("is-good", "is-bad");
  if (kind) pill.classList.add(`is-${kind}`);
  $("#gpuStatusText").textContent = label;
}

function renderSystem() {
  const system = state.system;
  if (!system) return;
  const gpu = system.runtime?.gpu || {};
  const cuda = Boolean(gpu.available);
  const gpuName = gpu.name || "无可用 CUDA";
  setGpuStatus(cuda ? "good" : "bad", cuda ? gpuName.replace(/NVIDIA /, "") : "CPU ONLY");
  $("#gpuStatus").title = cuda
    ? `${gpuName} · CUDA ${gpu.cuda || "?"} · torch ${gpu.torch || "?"}`
    : "CUDA 不可用，将使用 CPU";
  $("#deviceHint").textContent = cuda
    ? `${gpuName} · ${system.runtime?.cuda_stats?.vram_total_mb || "?"} MB 显存`
    : `CPU · ${system.runtime?.cpu_count || "?"} 线程`;
  const footer = $("#footerGpu");
  if (footer) footer.textContent = `PyTorch ${gpu.torch || "—"} · ${cuda ? gpuName : "CPU only"}`;
  renderAboutRuntime(system);

  const gpuSeg = $('#deviceSeg [data-device="gpu"]');
  if (gpuSeg) {
    gpuSeg.disabled = !cuda;
    gpuSeg.title = cuda ? gpuName : "未检测到 CUDA";
  }
  if (!cuda) setDevice("cpu");

  const preferred = renderModelOptions(system);
  const contentReady = system.runtime?.assets?.contentvec?.ready;
  const rmvpeReady = system.runtime?.assets?.rmvpe?.ready;
  const separationReady = Boolean(system.separation?.ready);
  const songSeg = $('#modeSeg [data-mode="song"]');
  if (songSeg) {
    songSeg.disabled = !separationReady;
    songSeg.title = separationReady ? "Demucs 分离人声，保留伴奏" : "Demucs 未就绪：请在设置中下载";
  }
  if (!separationReady && state.keepAccompaniment) {
    setMode("vocal");
    toast("Demucs 分离模型未就绪，已切换为纯人声模式", "error");
  }

  const setupBanner = $("#setupBanner");
  const problems = [];
  if (!preferred) problems.push("缺少大肥鱼 RVC 权重");
  if (!contentReady) problems.push("缺少 ContentVec 编码器");
  if (!rmvpeReady) problems.push("RMVPE 未下载，将使用 YIN 音高提取");
  if (problems.length) {
    setupBanner.hidden = false;
    $("#setupBannerText").textContent = `${problems.join("；")}。运行 scripts/download_models.py --all 或查看 README 安装章节。`;
  } else {
    setupBanner.hidden = true;
  }

  const rmvpeOption = $('#f0Method option[value="rmvpe"]');
  if (rmvpeOption) {
    rmvpeOption.disabled = !rmvpeReady;
    rmvpeOption.textContent = rmvpeReady ? "RMVPE · 推荐" : "RMVPE · 未下载";
  }
  if (!rmvpeReady && $("#f0Method").value === "rmvpe") $("#f0Method").value = "yin";

  const canConvert = Boolean(preferred?.ready && contentReady);
  $("#convertBtn").disabled = !canConvert;
  $("#convertBtn .convert-btn-sub").textContent = canConvert
    ? "本地 GPU / CPU 推理"
    : "请先下载模型文件";
  $("#tabCount").textContent = String(system.engine?.load_count || 0);
  restorePreferences();
  updateF0Buttons();
  populateModelSelects();
  updateActiveModelInfo();
  loadTtsVoices();
  if (!cuda) {
    setTtsDevice("cpu");
    disableGpuSegments();
  }
}

/* --------------------------------------------------------------- debug logs */
export async function loadDebugLogs() {
  const box = $("#debugLog");
  if (!box) return;
  try {
    const data = await api("/api/debug/logs?lines=400");
    $("#debugLevel").textContent = data.level || "INFO";
    box.textContent = data.lines || "日志为空";
    box.scrollTop = box.scrollHeight;
  } catch (error) {
    box.textContent = error.message;
  }
}

export function bindSystem() {
  on("#debugRefresh", "click", loadDebugLogs);
  on("#setupRefresh", "click", () => loadSystem(true));
}
