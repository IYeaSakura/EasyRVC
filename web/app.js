/* EasyRVC frontend — vanilla JS, no build step. */
(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const state = {
    system: null,
    models: [],
    file: null,
    inputUrl: null,
    job: null,
    pollTimer: null,
    tickTimer: null,
    startedAt: 0,
    lastStage: "",
    logs: [],
    inputPeaks: null,
    outputPeaks: null,
    history: [],
    audioCtx: null,
    busy: false,
  };

  const DEFAULTS = { pitch: 0, indexRate: 0.3, protect: 0.33, rmsMix: 1.0, runs: "1", f0Method: "rmvpe" };

  const fmt = {
    sec(value, digits = 2) {
      if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
      const n = Number(value);
      if (n >= 60) {
        const m = Math.floor(n / 60);
        const s = n - m * 60;
        return `${m}m ${s.toFixed(1)}s`;
      }
      return `${n.toFixed(digits)}s`;
    },
    clock(seconds) {
      const n = Math.max(0, Math.floor(seconds));
      return `${String(Math.floor(n / 60)).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`;
    },
    rtf(value) {
      if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
      return Number(value).toFixed(3);
    },
    mb(value) {
      if (value === null || value === undefined) return "—";
      return `${Math.round(Number(value))} MB`;
    },
    pct(value) { return `${Math.round(Number(value || 0) * 100)}%`; },
    bytes(value) {
      if (!value) return "—";
      if (value > 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
      return `${(value / 1024).toFixed(0)} KB`;
    },
    time(iso) {
      if (!iso) return "—";
      try {
        const d = new Date(iso);
        return d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
      } catch { return iso; }
    },
  };

  async function api(url, options = {}) {
    const response = await fetch(url, options);
    let payload = null;
    const type = response.headers.get("content-type") || "";
    if (type.includes("application/json")) {
      payload = await response.json().catch(() => null);
    }
    if (!response.ok) {
      const detail = payload && (payload.detail || payload.error);
      throw new Error(typeof detail === "string" ? detail : `请求失败 (${response.status})`);
    }
    return payload;
  }

  function toast(message, kind = "") {
    const stack = $("#toastStack");
    const node = document.createElement("div");
    node.className = `toast ${kind}`;
    node.textContent = message;
    stack.appendChild(node);
    setTimeout(() => {
      node.style.opacity = "0";
      node.style.transform = "translateY(6px)";
      setTimeout(() => node.remove(), 250);
    }, 4200);
  }

  /* ------------------------------------------------------------- navigation */
  function activateTab(name) {
    $$(".tab").forEach((tab) => tab.classList.toggle("is-active", tab.dataset.tab === name));
    $$(".tab-panel").forEach((panel) => panel.classList.toggle("is-active", panel.id === `tab-${name}`));
    if (name === "research") loadResearch();
    if (history.replaceState) history.replaceState(null, "", `#${name}`);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function bindTabs() {
    $$(".tab").forEach((tab) => tab.addEventListener("click", () => activateTab(tab.dataset.tab)));
    window.addEventListener("hashchange", () => {
      const name = (location.hash || "#convert").replace("#", "");
      if (["convert", "research", "about"].includes(name)) activateTab(name);
    });
    const initial = (location.hash || "#convert").replace("#", "");
    if (["convert", "research", "about"].includes(initial)) activateTab(initial);
  }

  /* ------------------------------------------------------------- system info */
  async function loadSystem(showToast = false) {
    try {
      const system = await api("/api/system");
      state.system = system;
      state.models = Object.values(system.models || {});
      renderSystem();
      if (showToast) toast("模型状态已刷新", "success");
    } catch (error) {
      setGpuStatus("bad", "后端未连接");
      toast(error.message, "error");
    }
  }

  function setGpuStatus(kind, text) {
    const pill = $("#gpuStatus");
    pill.classList.remove("is-good", "is-bad");
    if (kind) pill.classList.add(`is-${kind}`);
    $("#gpuStatusText").textContent = text;
  }

  function renderSystem() {
    const system = state.system;
    if (!system) return;
    const gpu = system.runtime?.gpu || {};
    const cuda = Boolean(gpu.available);
    const gpuName = gpu.name || "无可用 CUDA";
    setGpuStatus(cuda ? "good" : "bad", cuda ? gpuName.replace(/NVIDIA /, "") : "CPU ONLY");
    $("#gpuStatus").title = cuda ? `${gpuName} · CUDA ${gpu.cuda || "?"} · torch ${gpu.torch || "?"}` : "CUDA 不可用，将使用 CPU";
    $("#deviceHint").textContent = cuda
      ? `${gpuName} · ${system.runtime?.cuda_stats?.vram_total_mb || "?"} MB 显存`
      : `CPU · ${system.runtime?.cpu_count || "?"} 线程`;
    $("#footerGpu").textContent = cuda ? gpuName : "CPU only";
    const foot = document.querySelector(".footer span:last-child");
    if (foot) foot.innerHTML = `PyTorch ${gpu.torch || "—"} · FastAPI · ${cuda ? gpuName : "CPU only"}`;

    const gpuSeg = $('#deviceSeg [data-device="gpu"]');
    if (gpuSeg) {
      gpuSeg.disabled = !cuda;
      gpuSeg.title = cuda ? gpuName : "未检测到 CUDA";
    }
    if (!cuda) setDevice("cpu", false);

    const modelSelect = $("#modelSelect");
    modelSelect.innerHTML = "";
    const defaultId = system.default_model;
    let firstReady = null;
    for (const model of state.models) {
      const option = document.createElement("option");
      option.value = model.id;
      option.textContent = `${model.name} · ${model.version}`;
      if (!model.ready) {
        option.disabled = true;
        option.textContent += "（未下载）";
      } else if (!firstReady) {
        firstReady = model.id;
      }
      if (model.id === defaultId) option.dataset.default = "1";
      modelSelect.appendChild(option);
    }
    const preferred = state.models.find((m) => m.id === defaultId && m.ready) || state.models.find((m) => m.ready);
    if (preferred) modelSelect.value = preferred.id;
    modelSelect.disabled = !preferred;

    const active = state.models.find((m) => m.id === modelSelect.value) || preferred;
    const modelState = $("#modelState");
    modelState.classList.remove("is-good", "is-bad");
    if (active?.ready) {
      modelState.classList.add("is-good");
      modelState.innerHTML = `<span class="mini-dot"></span> 就绪 · ${active.checkpoint?.sample_rate || active.sample_rate || 40000} Hz · ${active.checkpoint?.version || "v2"}`;
      $("#modelBadge").textContent = (active.checkpoint?.version || "v2").toUpperCase();
    } else {
      modelState.classList.add("is-bad");
      modelState.innerHTML = `<span class="mini-dot"></span> 权重未就绪`;
      $("#modelBadge").textContent = "—";
    }
    if (active?.source) $("#modelSource").href = active.source;

    const contentReady = system.runtime?.assets?.contentvec?.ready;
    const rmvpeReady = system.runtime?.assets?.rmvpe?.ready;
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
  }

  /* ------------------------------------------------------------- preferences */
  function savePreferences() {
    const prefs = {
      device: currentDevice(),
      f0: currentF0(),
      pitch: $("#pitch").value,
      indexRate: $("#indexRate").value,
      protect: $("#protect").value,
      rmsMix: $("#rmsMix").value,
      runs: $("#runs").value,
      f0Method: $("#f0Method").value,
      model: $("#modelSelect").value,
    };
    try { localStorage.setItem("easyrvc.prefs", JSON.stringify(prefs)); } catch { /* ignore */ }
  }

  function restorePreferences() {
    let prefs = {};
    try { prefs = JSON.parse(localStorage.getItem("easyrvc.prefs") || "{}"); } catch { prefs = {}; }
    if (prefs.device === "gpu" && !state.system?.runtime?.gpu?.available) prefs.device = "cpu";
    setDevice(prefs.device === "cpu" ? "cpu" : "gpu", false);
    if (prefs.f0 === "gpu" && currentDevice() === "gpu") setF0("gpu", false);
    else setF0("cpu", false);
    if (prefs.pitch !== undefined) $("#pitch").value = prefs.pitch;
    if (prefs.indexRate !== undefined) $("#indexRate").value = prefs.indexRate;
    if (prefs.protect !== undefined) $("#protect").value = prefs.protect;
    if (prefs.rmsMix !== undefined) $("#rmsMix").value = prefs.rmsMix;
    if (prefs.runs !== undefined) $("#runs").value = prefs.runs;
    if (prefs.f0Method && !$(`#f0Method option[value="${prefs.f0Method}"]`)?.disabled) $("#f0Method").value = prefs.f0Method;
    if (prefs.model && state.models.some((m) => m.id === prefs.model && m.ready)) $("#modelSelect").value = prefs.model;
    updateSliderLabels();
    updateF0Buttons();
  }

  function currentDevice() {
    return $('#deviceSeg .seg.is-active')?.dataset.device || "cpu";
  }

  function currentF0() {
    return $('#f0Seg .seg.is-active')?.dataset.f0 || "cpu";
  }

  function setDevice(device, persist = true) {
    $$("#deviceSeg .seg").forEach((seg) => seg.classList.toggle("is-active", seg.dataset.device === device));
    updateF0Buttons();
    if (persist) savePreferences();
  }

  function setF0(f0, persist = true) {
    $$("#f0Seg .seg").forEach((seg) => seg.classList.toggle("is-active", seg.dataset.f0 === f0));
    if (persist) savePreferences();
  }

  function updateF0Buttons() {
    const cpu = currentDevice() === "cpu";
    const gpuAvailable = Boolean(state.system?.runtime?.gpu?.available);
    const gpuButton = $('#f0Seg [data-f0="gpu"]');
    if (gpuButton) {
      gpuButton.disabled = cpu || !gpuAvailable;
      gpuButton.title = cpu ? "主设备为 CPU 时 F0 也在 CPU" : !gpuAvailable ? "CUDA 不可用" : "F0 在 GPU 上运行";
    }
    if (cpu && currentF0() === "gpu") setF0("cpu", false);
  }

  function updateSliderLabels() {
    $("#pitchValue").textContent = $("#pitch").value;
    $("#indexRateValue").textContent = Number($("#indexRate").value).toFixed(2);
    $("#protectValue").textContent = Number($("#protect").value).toFixed(2);
    $("#rmsMixValue").textContent = Number($("#rmsMix").value).toFixed(2);
  }

  function bindControls() {
    $("#deviceSeg").addEventListener("click", (event) => {
      const button = event.target.closest(".seg");
      if (!button || button.disabled) return;
      setDevice(button.dataset.device);
    });
    $("#f0Seg").addEventListener("click", (event) => {
      const button = event.target.closest(".seg");
      if (!button || button.disabled) return;
      setF0(button.dataset.f0);
    });
    ["#pitch", "#indexRate", "#protect", "#rmsMix"].forEach((selector) => {
      $(selector).addEventListener("input", () => {
        updateSliderLabels();
        savePreferences();
      });
    });
    ["#runs", "#f0Method"].forEach((selector) => $(selector).addEventListener("change", savePreferences));
    $("#modelSelect").addEventListener("change", () => {
      const model = state.models.find((m) => m.id === $("#modelSelect").value);
      if (model?.source) $("#modelSource").href = model.source;
      savePreferences();
    });
    $("#resetParams").addEventListener("click", () => {
      $("#pitch").value = DEFAULTS.pitch;
      $("#indexRate").value = DEFAULTS.indexRate;
      $("#protect").value = DEFAULTS.protect;
      $("#rmsMix").value = DEFAULTS.rmsMix;
      $("#runs").value = DEFAULTS.runs;
      const rmvpeReady = state.system?.runtime?.assets?.rmvpe?.ready;
      $("#f0Method").value = rmvpeReady ? DEFAULTS.f0Method : "yin";
      updateSliderLabels();
      savePreferences();
      toast("参数已恢复默认");
    });
    $("#modelDetailsBtn").addEventListener("click", () => activateTab("about"));
    $("#setupRefresh").addEventListener("click", () => loadSystem(true));
    document.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
        event.preventDefault();
        startConversion();
      }
    });
  }

  /* ------------------------------------------------------------- file input */
  function bindFileInput() {
    const dropzone = $("#dropzone");
    const input = $("#fileInput");
    dropzone.addEventListener("click", () => input.click());
    dropzone.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); input.click(); }
    });
    input.addEventListener("change", () => { if (input.files?.[0]) handleFile(input.files[0]); input.value = ""; });
    ["dragenter", "dragover"].forEach((name) => dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dropzone.classList.add("is-drag");
    }));
    ["dragleave", "drop"].forEach((name) => dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dropzone.classList.remove("is-drag");
    }));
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

  function validateFile(file) {
    const allowed = [".wav", ".mp3", ".flac", ".ogg", ".oga"];
    const suffix = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
    if (!allowed.includes(suffix)) return `不支持 ${suffix || "该"} 格式，请上传 WAV / MP3 / FLAC / OGG`;
    if (file.size > 80 * 1024 * 1024) return "文件超过 80 MB 上限";
    return null;
  }

  async function handleFile(file) {
    const problem = validateFile(file);
    if (problem) { toast(problem, "error"); return; }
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
      $("#fileSub").textContent = `${fmt.seconds(duration, 1)} · ${fmt.bytes(file.size)} · ${file.type || "audio"}`;
      $("#fileMeta").textContent = `${fmt.seconds(duration, 1)} · ${fmt.bytes(file.size)}`;
    };
    player.onerror = () => {
      $("#fileSub").textContent = `${fmt.bytes(file.size)} · 浏览器无法预览，仍可提交转换`;
    };
    player.load();
    const decoded = await drawFromArrayBuffer(await file.arrayBuffer(), $("#inputWave"), "#38bdf8");
    if (decoded) {
      state.inputPeaks = decoded.peaks;
      const detail = `${fmt.seconds(decoded.duration, 1)} · ${fmt.bytes(file.size)} · ${file.type || "audio"}`;
      $("#fileSub").textContent = detail;
      $("#fileMeta").textContent = `${fmt.seconds(decoded.duration, 1)} · ${fmt.bytes(file.size)}`;
    }
  }

  function clearFile(showDrop = true) {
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

  async function drawFromArrayBuffer(buffer, canvas, color) {
    try {
      if (!state.audioCtx) state.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const decoded = await state.audioCtx.decodeAudioData(buffer.slice(0));
      const channel = decoded.getChannelData(0);
      const peaks = computePeaks(channel, 520);
      drawPeaks(canvas, peaks, color);
      return { peaks, duration: decoded.duration };
    } catch {
      drawPlaceholder(canvas, color);
      return null;
    }
  }

  function computePeaks(samples, buckets) {
    const peaks = [];
    const size = Math.max(1, Math.floor(samples.length / buckets));
    for (let i = 0; i < buckets; i += 1) {
      let peak = 0;
      const start = i * size;
      for (let j = 0; j < size; j += 1) peak = Math.max(peak, Math.abs(samples[start + j] || 0));
      peaks.push(peak);
    }
    const top = Math.max(...peaks, 0.0001);
    return peaks.map((p) => p / top);
  }

  function setupCanvas(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(1, Math.floor(rect.width * dpr));
    const height = Math.max(1, Math.floor((rect.height || 80) * dpr));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, rect.width, height / dpr);
    return { ctx, width: rect.width, height: height / dpr };
  }

  function drawPeaks(canvas, peaks, color) {
    if (!canvas || !peaks?.length) return;
    const { ctx, width, height } = setupCanvas(canvas);
    const middle = height / 2;
    const barWidth = Math.max(1, width / peaks.length * 0.72);
    const gap = width / peaks.length;
    ctx.fillStyle = color;
    ctx.globalAlpha = 0.9;
    peaks.forEach((peak, index) => {
      const amplitude = Math.max(1.2, Math.pow(peak, 0.8) * (height * 0.43));
      const x = index * gap;
      ctx.fillRect(x, middle - amplitude, barWidth, amplitude * 2);
    });
    ctx.globalAlpha = 0.18;
    ctx.fillStyle = color;
    ctx.fillRect(0, middle, width, 1);
  }

  function drawPlaceholder(canvas, color) {
    const peaks = Array.from({ length: 180 }, (_, index) => 0.15 + Math.abs(Math.sin(index * 0.43)) * 0.35);
    drawPeaks(canvas, peaks, color);
  }

  function clearCanvas(canvas) {
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, canvas.width, canvas.height);
  }

  function redrawCanvases() {
    if (state.inputPeaks) drawPeaks($("#inputWave"), state.inputPeaks, "#38bdf8");
    if (state.outputPeaks) drawPeaks($("#resultWave"), state.outputPeaks, "#2dd4bf");
    if (state.job?.metrics?.waveform && !state.outputPeaks) {
      state.outputPeaks = state.job.metrics.waveform;
      drawPeaks($("#resultWave"), state.outputPeaks, "#2dd4bf");
    }
  }

  /* ------------------------------------------------------------- conversion */
  async function startConversion() {
    if (state.busy) return;
    if (!state.file) { toast("先选择一段音频", "error"); return; }
    if (!state.system) { toast("后端尚未就绪", "error"); return; }
    const model = state.models.find((m) => m.id === $("#modelSelect").value);
    if (!model?.ready) { toast("模型文件未就绪，请先下载", "error"); return; }

    const form = new FormData();
    form.append("file", state.file, state.file.name);
    form.append("device", currentDevice());
    form.append("f0_device", currentF0());
    form.append("pitch", $("#pitch").value);
    form.append("index_rate", $("#indexRate").value);
    form.append("protect", $("#protect").value);
    form.append("rms_mix", $("#rmsMix").value);
    form.append("f0_method", $("#f0Method").value);
    form.append("runs", $("#runs").value);
    form.append("model_id", model.id);

    state.busy = true;
    state.job = null;
    state.outputPeaks = null;
    $("#resultPanel").hidden = true;
    $("#progressPanel").hidden = false;
    $("#progressFill").style.width = "0%";
    $("#progressPercent").textContent = "0%";
    $("#progressStage").textContent = "正在上传…";
    $("#consoleLines").innerHTML = "";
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

  async function pollJob(jobId) {
    stopPolling();
    try {
      const job = await api(`/api/jobs/${jobId}`);
      state.job = job;
      updateProgress(job);
      if (job.status === "done") {
        stopPolling();
        finishBusy();
        renderResult(job);
        setTimeout(() => { $("#progressPanel").hidden = true; }, 700);
        toast("转换完成，大肥鱼上线", "success");
        loadResearch();
        return;
      }
      if (["failed", "cancelled", "interrupted"].includes(job.status)) {
        stopPolling();
        finishBusy();
        const message = job.status === "failed" ? job.error || "转换失败" : job.status === "cancelled" ? "任务已取消" : "服务重启，任务中断";
        $("#progressStage").textContent = message;
        addLog(message);
        toast(message, "error");
        return;
      }
      state.pollTimer = setTimeout(() => pollJob(jobId), 700);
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
    if (job.stage && job.stage !== state.lastStage) {
      addLog(job.stage);
      state.lastStage = job.stage;
    }
    setStepper(progress, job.stage);
    if (job.status === "running") {
      $("#progressTitle").textContent = currentDevice() === "gpu" ? "GPU 正在雕琢声音…" : "CPU 正在慢慢雕琢…";
    }
  }

  function stageIndex(progress) {
    if (progress < 0.11) return 0;
    if (progress < 0.17) return 1;
    if (progress < 0.35) return 2;
    if (progress < 0.94) return 3;
    return 4;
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

  function addLog(message) {
    if (!message) return;
    state.logs.push(message);
    if (state.logs.length > 60) state.logs.shift();
    const lines = $("#consoleLines");
    lines.innerHTML = state.logs.map((line) => `<div>${escapeHtml(line)}</div>`).join("");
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

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
  }

  /* ------------------------------------------------------------- result view */
  function renderResult(job) {
    const metrics = job.metrics || {};
    const inputUrl = job.input_url || `/api/jobs/${job.id}/input`;
    const outputUrl = job.audio_url || `/api/jobs/${job.id}/audio`;
    $("#originalPlayer").src = inputUrl;
    $("#resultPlayer").src = outputUrl;
    $("#downloadWav").href = `${outputUrl}?download=1`;
    $("#downloadMp3").href = `/api/jobs/${job.id}/audio?format=mp3`;
    $("#downloadMp3").title = "若 MP3 编码器可用则下载";

    const total = metrics.elapsed_mean_s ?? job.elapsed;
    const values = [
      ["总耗时", fmt.sec(total), `${metrics.runs || 1} run${Number(metrics.runs || 1) > 1 ? "s" : ""}`],
      ["RTF", fmt.rtf(metrics.rtf), metrics.rtf ? "越低越快" : "—"],
      ["Speed", metrics.speed_x ? `${metrics.speed_x}×` : "—", "音频 / 耗时"],
      ["峰值显存", fmt.mb(metrics.peak_vram_mb), metrics.device === "gpu" ? "allocated" : "CPU 模式"],
      ["F0 提取", fmt.sec(metrics.f0_seconds, 3), `${metrics.f0_device || "cpu"} · ${metrics.f0_method || "rmvpe"}`],
      ["推理", fmt.sec(metrics.inference_seconds, 3), `${metrics.segments || "—"} 段`],
      ["模型加载", metrics.model_load_s ? fmt.sec(metrics.model_load_s) : "已缓存", metrics.faiss_ready ? "FAISS ready" : "FAISS 未安装"],
      ["索引", metrics.index_used ? `ON · ${Number(metrics.index_rate).toFixed(2)}` : "OFF", metrics.index_available ? "可用" : "未启用"],
    ];
    $("#metricsGrid").innerHTML = values.map(([label, value, sub]) => `
      <div class="metric"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong><small>${escapeHtml(sub)}</small></div>
    `).join("");

    $("#resultFootnote").textContent = `${metrics.model_label || "Feiyu"} · ${String(metrics.device || job.device).toUpperCase()} · ${metrics.audio_duration_s || "?"}s 输入 · ${metrics.output_sr || 40000} Hz 输出`;

    state.outputPeaks = metrics.waveform || null;
    $("#resultPanel").hidden = false;
    requestAnimationFrame(() => {
      if (state.outputPeaks) drawPeaks($("#resultWave"), state.outputPeaks, "#2dd4bf");
      drawOriginalFromUrl(inputUrl);
      $("#resultPanel").scrollIntoView({ behavior: "smooth", block: "start" });
    });

    const runs = job.runs || [];
    const block = $("#benchmarkBlock");
    if (runs.length > 1) {
      block.hidden = false;
      const body = $("#benchmarkTable tbody");
      body.innerHTML = runs.map((run) => `
        <tr>
          <td>${run.run || "—"}</td>
          <td>${fmt.sec(run.elapsed_s, 3)}</td>
          <td>${fmt.rtf(run.rtf)}</td>
          <td>${fmt.sec(run.f0_s, 3)}</td>
          <td>${fmt.sec(run.inference_s, 3)}</td>
          <td>${fmt.mb(run.peak_vram_mb)}</td>
        </tr>`).join("");
    } else {
      block.hidden = true;
    }
    $("#cancelBtn").disabled = false;
    $("#elapsed").textContent = fmt.clock(job.elapsed || 0);
    setStepper(1, "转换完成");
  }

  async function drawOriginalFromUrl(url) {
    try {
      const response = await fetch(url);
      if (!response.ok) throw new Error("no input");
      const buffer = await response.arrayBuffer();
      await drawFromArrayBuffer(buffer, $("#originalWave"), "#38bdf8");
    } catch {
      drawPlaceholder($("#originalWave"), "#38bdf8");
    }
  }

  /* ------------------------------------------------------------- research */
  async function loadResearch() {
    await Promise.all([loadStats(), loadHistory()]);
  }

  async function loadStats() {
    try {
      const stats = await api("/api/stats");
      $("#statTotal").textContent = stats.total ?? 0;
      $("#statDone").textContent = `${stats.done ?? 0} 成功 · ${stats.failed ?? 0} 失败`;
      $("#statGpuRtf").textContent = stats.gpu?.avg_rtf !== null && stats.gpu?.avg_rtf !== undefined ? stats.gpu.avg_rtf.toFixed(3) : "—";
      $("#statGpuCount").textContent = stats.gpu?.count ? `${stats.gpu.count} 次 · 最快 ${stats.gpu.best_rtf}` : "暂无记录";
      $("#statCpuRtf").textContent = stats.cpu?.avg_rtf !== null && stats.cpu?.avg_rtf !== undefined ? stats.cpu.avg_rtf.toFixed(3) : "—";
      $("#statCpuCount").textContent = stats.cpu?.count ? `${stats.cpu.count} 次 · 最快 ${stats.cpu.best_rtf}` : "暂无记录";
      $("#statSpeedup").textContent = stats.gpu_speedup ? `${stats.gpu_speedup}×` : "—";
      $("#tabCount").textContent = String(stats.total ?? 0);
      drawRtfChart(stats.recent || []);
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function drawRtfChart(records) {
    const canvas = $("#rtfChart");
    if (!canvas) return;
    const { ctx, width, height } = setupCanvas(canvas);
    const data = records.filter((r) => r.metrics?.rtf).slice(0, 20).reverse();
    if (!data.length) {
      ctx.fillStyle = "#5e7182";
      ctx.font = "11px Consolas, monospace";
      ctx.textAlign = "center";
      ctx.fillText("完成一次转换后，这里会出现 RTF 曲线", width / 2, height / 2);
      return;
    }
    const padding = { left: 34, right: 8, top: 14, bottom: 22 };
    const chartW = width - padding.left - padding.right;
    const chartH = height - padding.top - padding.bottom;
    const max = Math.max(...data.map((r) => r.metrics.rtf), 0.01) * 1.2;
    ctx.strokeStyle = "rgba(148,177,198,.12)";
    ctx.fillStyle = "#5e7182";
    ctx.font = "8px Consolas, monospace";
    ctx.textAlign = "right";
    for (let i = 0; i <= 3; i += 1) {
      const y = padding.top + (chartH * i) / 3;
      ctx.beginPath();
      ctx.moveTo(padding.left, y);
      ctx.lineTo(width - padding.right, y);
      ctx.stroke();
      ctx.fillText((max * (1 - i / 3)).toFixed(2), padding.left - 5, y + 3);
    }
    const barW = chartW / data.length;
    data.forEach((job, index) => {
      const value = job.metrics.rtf;
      const barH = Math.max(2, (value / max) * chartH);
      const x = padding.left + index * barW + barW * 0.2;
      const y = padding.top + chartH - barH;
      ctx.fillStyle = job.device === "gpu" ? "#a78bfa" : "#f5b544";
      ctx.globalAlpha = 0.85;
      ctx.fillRect(x, y, Math.max(2, barW * 0.6), barH);
      ctx.globalAlpha = 1;
    });
    ctx.fillStyle = "#5e7182";
    ctx.textAlign = "center";
    ctx.fillText("older", padding.left + 18, height - 6);
    ctx.fillText("newest", width - padding.right - 22, height - 6);
  }

  async function loadHistory() {
    const params = new URLSearchParams({ limit: "100" });
    const device = $("#filterDevice").value;
    const status = $("#filterStatus").value;
    if (device) params.set("device", device);
    if (status) params.set("status", status);
    try {
      const payload = await api(`/api/history?${params}`);
      state.history = payload.jobs || [];
      renderHistory(state.history);
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function statusLabel(status) {
    return ({ done: "成功", failed: "失败", cancelled: "已取消", interrupted: "中断", running: "运行中", queued: "排队" })[status] || status;
  }

  function renderHistory(jobs) {
    const body = $("#historyBody");
    if (!jobs.length) {
      body.innerHTML = `<tr><td colspan="10" class="empty-cell">还没有转换记录</td></tr>`;
      return;
    }
    body.innerHTML = jobs.map((job) => {
      const m = job.metrics || {};
      return `<tr data-job="${job.id}">
        <td>${fmt.time(job.created_at)}</td>
        <td><span class="device-chip ${job.device}">${String(job.device).toUpperCase()}</span></td>
        <td>${escapeHtml(job.model_label || "Feiyu")}</td>
        <td>${fmt.sec(job.input_duration, 1)}</td>
        <td>${fmt.sec(job.elapsed || m.elapsed_mean_s)}</td>
        <td class="mono">${fmt.rtf(m.rtf)}</td>
        <td class="mono">${fmt.sec(m.f0_seconds, 2)}</td>
        <td class="mono">${fmt.mb(m.peak_vram_mb)}</td>
        <td><span class="status-chip ${job.status}">${statusLabel(job.status)}</span></td>
        <td><button class="row-action" data-detail="${job.id}">详情 →</button></td>
      </tr>`;
    }).join("");
    body.querySelectorAll("tr").forEach((row) => {
      row.addEventListener("click", () => openJobDialog(row.dataset.job));
    });
  }

  async function openJobDialog(jobId) {
    try {
      const job = await api(`/api/jobs/${jobId}`);
      $("#dialogTitle").textContent = `${job.model_label || "Feiyu"} · ${job.device?.toUpperCase()}`;
      const m = job.metrics || {};
      const details = [
        ["任务 ID", job.id], ["状态", statusLabel(job.status)], ["设备", `${job.device} / F0 ${job.f0_device}`],
        ["创建时间", fmt.time(job.created_at)], ["音频时长", fmt.sec(job.input_duration)],
        ["总耗时", fmt.sec(job.elapsed)], ["RTF", fmt.rtf(m.rtf)], ["Speed", m.speed_x ? `${m.speed_x}×` : "—"],
        ["F0 耗时", fmt.sec(m.f0_seconds, 3)], ["推理耗时", fmt.sec(m.inference_seconds, 3)],
        ["峰值显存", fmt.mb(m.peak_vram_mb)], ["模型加载", fmt.sec(m.model_load_s, 2)],
      ];
      const params = job.params || {};
      const html = `
        <h4>概览</h4>
        <div class="detail-grid">${details.map(([k, v]) => `<div class="detail-item"><span>${escapeHtml(k)}</span><strong>${escapeHtml(v ?? "—")}</strong></div>`).join("")}</div>
        <h4>参数</h4>
        <pre>${escapeHtml(JSON.stringify(params, null, 2))}</pre>
        <h4>指标</h4>
        <pre>${escapeHtml(JSON.stringify(m, null, 2))}</pre>
        ${job.status === "done" ? `<div style="display:flex;gap:8px;margin-top:14px"><a class="download-btn primary-download" href="/api/jobs/${job.id}/audio">下载 WAV</a><a class="download-btn" href="/api/jobs/${job.id}/audio?format=mp3">MP3</a></div>` : ""}
      `;
      $("#dialogBody").innerHTML = html;
      $("#jobDialog").showModal();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function bindResearch() {
    $("#refreshHistory").addEventListener("click", loadResearch);
    $("#filterDevice").addEventListener("change", loadHistory);
    $("#filterStatus").addEventListener("change", loadHistory);
    $("#closeDialog").addEventListener("click", () => $("#jobDialog").close());
    $("#jobDialog").addEventListener("click", (event) => {
      if (event.target === $("#jobDialog")) $("#jobDialog").close();
    });
    window.addEventListener("resize", () => {
      if (state.job?.status === "done") redrawCanvases();
    });
  }

  /* ------------------------------------------------------------- boot */
  async function init() {
    bindTabs();
    bindControls();
    bindFileInput();
    bindResearch();
    updateSliderLabels();
    drawPlaceholder($("#inputWave"), "#38bdf8");
    await loadSystem();
    try {
      const stats = await api("/api/stats");
      $("#tabCount").textContent = String(stats.total || 0);
    } catch { /* ignore */ }
    setInterval(() => {
      if (document.querySelector('#tab-research.is-active')) loadStats();
    }, 30000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
