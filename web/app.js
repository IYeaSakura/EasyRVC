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
    keepAccompaniment: true,
    modelPrefs: {},
    ttsJob: null,
    ttsBusy: false,
    ttsTimer: null,
    realtimeTimer: null,
    realtimeRunning: false,
    auth: { enabled: false, authenticated: true, kind: "local" },
    nodeMode: false,
    sepFile: null,
    sepBusy: false,
    sepJob: null,
  };
  try {
    state.modelPrefs = JSON.parse(localStorage.getItem("easyrvc.modelParams") || "{}") || {};
  } catch {
    state.modelPrefs = {};
  }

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
      if (response.status === 401 && !url.includes("/api/auth/login")) showLogin();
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
    if (name === "about") { loadRelay(true); loadDebugLogs(); }
    if (name === "tts") loadTtsVoices();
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
    if (["convert", "separate", "tts", "research", "about"].includes(initial)) activateTab(initial);
  }

  /* ------------------------------------------------------------- system info */
  async function loadSystem(showToast = false) {
    try {
      const system = await api("/api/system");
      state.system = system;
      state.models = Object.values(system.models || {});
      if ($("#aboutVersion")) $("#aboutVersion").textContent = `v${system.version || "1.0.0"}`;
      renderSystem();
      if (showToast) toast("模型状态已刷新", "success");
    } catch (error) {
      setGpuStatus("bad", "后端未连接");
      toast(error.message, "error");
    }
  }

  function renderAboutRuntime(system) {
    const box = $("#aboutRuntime");
    if (!box) return;
    const r = system.runtime || {};
    const gpu = r.gpu || {};
    const stats = r.cuda_stats || {};
    const vram = Number(stats.vram_total_mb || 0);
    const device = gpu.available
      ? `${escapeHtml(gpu.name || "CUDA GPU")} · ${vram ? `${Math.round(vram)} MB 显存` : "显存未知"}`
      : `CPU only · ${r.cpu_count || "?"} 线程`;
    const cuda = gpu.available ? `CUDA ${escapeHtml(gpu.cuda || "?")} · compute ${escapeHtml(gpu.capability || "?")}` : "CUDA 不可用";
    const torch = `PyTorch ${escapeHtml(gpu.torch || "?")} · Python ${escapeHtml(r.python || "?")}`;
    const memory = r.memory_total_gb ? `${escapeHtml(r.platform || "")} · ${r.memory_total_gb} GB RAM` : escapeHtml(r.platform || "");
    box.innerHTML = `<p><strong>${device}</strong></p><p>${cuda} · ${torch}</p><p>${memory}${r.faiss?.ready ? ` · FAISS ${escapeHtml(r.faiss.version || "")}` : ""}</p><p>RVC：Applio vendor · ContentVec · RMVPE · HiFi-GAN</p><p>分离：Demucs htdemucs · TTS：Edge / Windows SAPI</p><p>数据：<code>data/</code> · 输出：<code>data/jobs/</code></p>`;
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
    const footer = $("#footerGpu");
    if (footer) footer.textContent = `PyTorch ${gpu.torch || "—"} · ${cuda ? gpuName : "CPU only"}`;
    renderAboutRuntime(system);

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
    if (active?.source) $("#modelSource").href = active.source;

    const contentReady = system.runtime?.assets?.contentvec?.ready;
    const rmvpeReady = system.runtime?.assets?.rmvpe?.ready;
    const separationReady = Boolean(system.separation?.ready);
    const songSeg = $('#modeSeg [data-mode="song"]');
    if (songSeg) {
      songSeg.disabled = !separationReady;
      songSeg.title = separationReady ? "Demucs 分离人声，保留伴奏" : "Demucs 未就绪：请在设置中下载";
    }
    if (!separationReady && state.keepAccompaniment) {
      setMode("vocal", false);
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
      $$("#rtDeviceSeg .seg").forEach((seg) => {
        if (seg.dataset.device === "gpu") seg.disabled = true;
      });
      $$("#rtF0Seg .seg").forEach((seg) => {
        if (seg.dataset.f0 === "gpu") seg.disabled = true;
      });
    }
  }

  /* ------------------------------------------------------------- theme */
  const THEME_ICONS = {
    sun: '<svg class="sun" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="4" stroke="currentColor" stroke-width="1.6"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
    moon: '<svg class="moon" viewBox="0 0 24 24" fill="none"><path d="M20 15.2A8.2 8.2 0 0 1 8.8 4a8.5 8.5 0 1 0 11.2 11.2Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>',
  };

  function applyTheme(theme, persist = true) {
    const next = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    document.documentElement.style.colorScheme = next;
    for (const button of [$("#themeToggle"), $("#nodeThemeToggle")]) {
      if (!button) continue;
      button.innerHTML = THEME_ICONS[next === "dark" ? "sun" : "moon"];
      button.title = next === "dark" ? "切换到浅色主题" : "切换到深色主题";
      button.setAttribute("aria-label", button.title);
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", next === "dark" ? "#141613" : "#f4f0e7");
    if (persist) {
      try { localStorage.setItem("easyrvc.theme", next); } catch { /* ignore */ }
    }
  }

  function bindTheme() {
    const current = document.documentElement.dataset.theme || "light";
    applyTheme(current, false);
    const toggleTheme = () => applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
    $("#themeToggle")?.addEventListener("click", toggleTheme);
    $("#nodeThemeToggle")?.addEventListener("click", toggleTheme);
  }

  /* ------------------------------------------------------------- auth */
  async function loadAuth() {
    try {
      const response = await fetch("/api/auth/status", { cache: "no-store" });
      state.auth = await response.json();
    } catch {
      state.auth = { enabled: false, authenticated: true, kind: "local" };
    }
    renderAuth();
    return state.auth;
  }

  function renderAuth() {
    const auth = state.auth || {};
    const button = $("#authButton");
    if (button) {
      button.hidden = !auth.enabled;
      button.textContent = auth.authenticated ? "退出" : "登录";
    }
    const panel = $("#authKeysPanel");
    if (panel) panel.hidden = !(auth.enabled && auth.authenticated);
    if (auth.enabled && auth.authenticated) loadKeys();
  }

  function showLogin() {
    const screen = $("#loginScreen");
    if (!screen) return;
    screen.hidden = false;
    setTimeout(() => $("#loginPassword")?.focus(), 50);
  }

  function hideLogin() {
    const screen = $("#loginScreen");
    if (screen) screen.hidden = true;
    const error = $("#loginError");
    if (error) error.textContent = "";
  }

  async function submitLogin(event) {
    event.preventDefault();
    const error = $("#loginError");
    error.textContent = "";
    const response = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: $("#loginPassword").value }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      error.textContent = payload.detail || "登录失败";
      return;
    }
    $("#loginPassword").value = "";
    await loadAuth();
    hideLogin();
    await reloadAfterLogin();
  }

  async function logout() {
    await fetch("/api/auth/logout", { method: "POST" });
    await loadAuth();
    showLogin();
    toast("已退出登录");
  }

  async function reloadAfterLogin() {
    const relay = await loadRelay(true);
    if (relay?.node_mode) {
      setNodeMode(true);
      return;
    }
    await loadSystem();
    try {
      const stats = await api("/api/stats");
      $("#tabCount").textContent = String(stats.total || 0);
    } catch { /* ignore */ }
    loadRecentSidebar();
  }

  async function loadKeys() {
    const box = $("#keyList");
    if (!box || !state.auth.enabled) return;
    try {
      const payload = await api("/api/auth/keys");
      const keys = payload.keys || [];
      box.innerHTML = keys.length
        ? keys.map((key) => `<div class="key-item"><div><strong>${escapeHtml(key.name)}</strong><br><small>${escapeHtml(key.prefix)}… · ${escapeHtml((key.scopes || []).join(", "))}${key.revoked_at ? " · 已吊销" : ""}</small></div>${key.revoked_at ? "" : `<button class="row-action" data-revoke="${key.id}">吊销</button>`}</div>`).join("")
        : `<div class="empty-note">还没有密钥</div>`;
      box.querySelectorAll("[data-revoke]").forEach((button) => {
        button.addEventListener("click", () => revokeKey(button.dataset.revoke));
      });
    } catch (error) {
      box.innerHTML = `<div class="empty-note">${escapeHtml(error.message)}</div>`;
    }
  }

  async function createKey(name) {
    try {
      const payload = await api("/api/auth/keys", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name || "我的脚本", scopes: ["read", "convert"] }),
      });
      $("#newKeyValue").textContent = payload.key.key;
      $("#newKeyBox").hidden = false;
      toast("密钥已生成，只显示这一次", "success");
      loadKeys();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function revokeKey(keyId) {
    if (!confirm("确定吊销这个密钥？")) return;
    try {
      await api(`/api/auth/keys/${keyId}`, { method: "DELETE" });
      toast("密钥已吊销");
      loadKeys();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function bindAuth() {
    $("#authButton")?.addEventListener("click", () => {
      if (state.auth.authenticated) logout();
      else showLogin();
    });
    $("#loginForm")?.addEventListener("submit", submitLogin);
    $("#logoutButton")?.addEventListener("click", logout);
    $("#createKey")?.addEventListener("click", () => {
      const name = prompt("密钥名称", "我的脚本");
      if (name !== null) createKey(name);
    });
    $("#createKeyInline")?.addEventListener("click", () => createKey($("#keyName")?.value));
    $("#copyKey")?.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("#newKeyValue").textContent || "");
        toast("已复制密钥", "success");
      } catch {
        toast("复制失败，请手动选择", "error");
      }
    });
  }

  /* ------------------------------------------------------------- import model */
  async function importModel() {
    const pth = $("#importPth")?.files?.[0];
    const modelId = $("#importId")?.value.trim().toLowerCase() || "";
    if (!pth) { toast("请选择 .pth 权重", "error"); return; }
    if (!/^[a-z0-9][a-z0-9_-]{1,31}$/.test(modelId)) {
      toast("模型 ID 只能使用 2–32 位小写字母、数字、- 或 _", "error");
      return;
    }
    const form = new FormData();
    form.append("pth", pth);
    const index = $("#importIndex")?.files?.[0];
    if (index) form.append("index", index);
    form.append("model_id", modelId);
    form.append("name", $("#importName")?.value || modelId);
    form.append("description", $("#importDesc")?.value || "");
    form.append("license", $("#importLicense")?.value || "");
    const button = $("#importModelBtn");
    const message = $("#importMessage");
    button.disabled = true;
    message.className = "relay-message";
    message.textContent = "正在上传并校验模型…";
    try {
      const result = await api("/api/models/import", { method: "POST", body: form });
      message.className = "relay-message is-good";
      message.textContent = `已导入 ${result.model.name} · ${result.model.checkpoint?.sample_rate || result.model.sample_rate} Hz`;
      $("#importPth").value = "";
      $("#importIndex").value = "";
      $("#importId").value = "";
      $("#importName").value = "";
      $("#importDesc").value = "";
      $("#importLicense").value = "";
      await loadSystem();
      populateModelSelects();
      applyModelParams(currentModelId());
      toast("模型已导入，可在音色模型中选择", "success");
    } catch (error) {
      message.className = "relay-message is-bad";
      message.textContent = error.message;
      toast(error.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  function bindModelImport() {
    $("#importModelBtn")?.addEventListener("click", importModel);
  }

  /* ------------------------------------------------------------- debug log */
  async function loadDebugLogs() {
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

  function bindDebugLogs() {
    $("#debugRefresh")?.addEventListener("click", loadDebugLogs);
  }

  /* ------------------------------------------------------------- relay node */
  let relayPoll = null;

  async function loadRelay(force = false) {
    try {
      const data = await api("/api/relay/status");
      state.relay = data;
      renderRelay(data, force);
      return data;
    } catch (error) {
      const message = $("#relayMessage");
      if (message) { message.textContent = error.message; message.className = "relay-message is-bad"; }
      return null;
    }
  }

  function renderRelay(data, force = false) {
    if (!data) return;
    if (force) {
      $("#relayUrl").value = data.url || "";
      $("#relayAgentId").value = data.agent_id || "local-gpu";
      $("#relayName").value = data.name || "本地 GPU";
      $("#relayLocalUrl").value = data.local_url || location.origin;
      $("#relayToken").value = "";
      $("#relayLocalKey").value = "";
      $("#relayToken").placeholder = data.token_set ? "已设置，留空保持不变" : "Agent Token";
      $("#relayLocalKey").placeholder = data.local_key_set ? "已设置，留空保持不变" : "本地也开公网模式时填写";
      $("#relayEnabled").checked = Boolean(data.enabled);
      const nodeToggle = $("#relayNodeMode");
      if (nodeToggle) nodeToggle.checked = Boolean(data.node_mode);
    }
    const stateLabel = data.running ? "RUNNING" : data.enabled ? "READY / STOPPED" : "未配置";
    $("#relayState").textContent = stateLabel;
    $("#relayState").className = `panel-note ${data.running ? "is-good" : ""}`;
    $("#relayStart").disabled = Boolean(data.running);
    $("#relayStop").disabled = !data.running;
    if (data.last_error) {
      $("#relayMessage").textContent = data.last_error;
      $("#relayMessage").className = "relay-message is-bad";
    } else if (!data.running) {
      $("#relayMessage").textContent = data.url ? "Agent 未运行" : "填写 Relay 地址和 Token 后启动";
      $("#relayMessage").className = "relay-message";
    }
    $("#relayLog").textContent = data.log_tail || "暂无 Agent 日志";
    renderNode(data);
    if (Boolean(data.node_mode) !== state.nodeMode) setNodeMode(Boolean(data.node_mode));
  }

  async function saveRelay(silent = false) {
    const payload = {
      url: $("#relayUrl").value.trim(),
      token: $("#relayToken").value.trim(),
      agent_id: $("#relayAgentId").value.trim(),
      name: $("#relayName").value.trim(),
      local_url: $("#relayLocalUrl").value.trim(),
      local_key: $("#relayLocalKey").value.trim(),
      enabled: $("#relayEnabled").checked || Boolean($("#relayNodeMode")?.checked),
      node_mode: $("#relayNodeMode")?.checked || false,
    };
    const data = await api("/api/relay/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.relay = data.relay;
    renderRelay(data.relay, true);
    if (data.relay.node_mode) setNodeMode(true);
    if (!silent) toast("中转配置已保存", "success");
    return data.relay;
  }

  async function testRelay() {
    try {
      await saveRelay(true);
      const result = await api("/api/relay/test", { method: "POST" });
      $("#relayMessage").textContent = `连接成功 · Relay ${result.test.latency_ms} ms · 本地 /api/health 正常 · 上报 ${result.test.models} 个模型`;
      $("#relayMessage").className = "relay-message is-good";
      renderRelay(result.relay);
      toast("Relay 连接正常", "success");
    } catch (error) {
      $("#relayMessage").textContent = error.message;
      $("#relayMessage").className = "relay-message is-bad";
      toast(error.message, "error");
    }
  }

  function setNodeMode(enabled) {
    state.nodeMode = Boolean(enabled);
    document.body.classList.toggle("node-mode", state.nodeMode);
    const screen = $("#nodeScreen");
    if (screen) screen.hidden = !state.nodeMode;
    if (state.nodeMode && state.relay) renderNode(state.relay);
  }

  function nodeLogText(entries, limit = 12) {
    const normalized = normalizeLogs(entries).slice(-limit);
    return normalized.length
      ? normalized.map((entry) => {
          const stamp = entry.t ? new Date(entry.t).toLocaleTimeString("zh-CN", { hour12: false }) : "--:--:--";
          return `${stamp}  ${entry.stage || ""}  ${entry.message || ""}`;
        }).join("\n")
      : "等待任务日志…";
  }

  function renderNode(data) {
    if (!data) return;
    const agent = data.agent || {};
    const current = agent.current_job;
    const state = agent.state || (data.running ? "starting" : "stopped");
    const stale = Boolean(agent.stale);
    let label = "未配置";
    let cls = "";
    if (data.url) {
      if (stale) { label = "心跳超时"; cls = "is-bad"; }
      else if (state === "error") { label = "异常"; cls = "is-bad"; }
      else if (state === "working" || state === "uploading") { label = "任务中"; cls = "is-work"; }
      else if (data.running) { label = "在线"; cls = "is-good"; }
      else { label = "已停止"; cls = "is-bad"; }
    }
    $("#nodeState").textContent = label;
    $("#nodeState").className = `node-state ${cls}`;
    $("#nodeRelayUrl").textContent = data.url || "未配置 Relay";
    $("#nodeLocalUrl").textContent = data.local_url || "—";
    $("#nodeAgentId").textContent = data.agent_id || "—";
    $("#nodePid").textContent = data.pid || "—";
    $("#nodeQueue").textContent = String(agent.queue_depth ?? 0);
    $("#nodeModels").textContent = String(agent.models_count ?? 0);
    $("#nodeWorkerState").textContent = state;
    const age = Number(agent.age_s ?? -1);
    $("#nodeHeartbeat").textContent = age >= 0 ? `${Math.round(age)}s 前` : "等待";
    $("#nodeLog").textContent = data.log_tail || "暂无 Agent 日志";
    const lastError = agent.last_error || data.last_error || "";
    $("#nodeLastError").textContent = /10061|Max retries|Connection refused|Failed to establish/i.test(lastError)
      ? `本地 EasyRVC 不可达（${data.local_url || "未填写"}）。请检查端口，或点设置页“使用当前页面地址”。`
      : lastError;
    if (!current) {
      $("#nodeCurrent").hidden = true;
      $("#nodeCurrentEmpty").hidden = false;
    } else {
      $("#nodeCurrent").hidden = false;
      $("#nodeCurrentEmpty").hidden = true;
      $("#nodeTaskKind").textContent = String(current.kind || "task").toUpperCase();
      $("#nodeTaskId").textContent = current.id || "—";
      $("#nodeTaskStage").textContent = current.stage || "处理中";
      $("#nodeTaskMeta").textContent = [current.model_id, current.device, current.input_name].filter(Boolean).join(" · ") || "—";
      const progress = Math.max(0, Math.min(1, Number(current.progress || 0)));
      $("#nodeTaskFill").style.width = `${Math.max(2, progress * 100)}%`;
      $("#nodeTaskPercent").textContent = `${Math.round(progress * 100)}%`;
      const uploadTotal = Number(current.upload_total_bytes || 0);
      const uploadProgress = Number(current.upload_progress || 0);
      $("#nodeUpload").hidden = !uploadTotal;
      if (uploadTotal) {
        $("#nodeUploadFill").style.width = `${Math.max(2, uploadProgress * 100)}%`;
        $("#nodeUploadPercent").textContent = `${Math.round(uploadProgress * 100)}%`;
      }
      $("#nodeTaskLogs").textContent = nodeLogText(current.logs || []);
    }
    const recent = agent.recent_tasks || [];
    $("#nodeRecent").innerHTML = recent.length
      ? recent.slice().reverse().map((task) => `<button type="button" class="node-recent-item" data-node-job="${escapeHtml(task.local_job_id || "")}" data-node-audio="${escapeHtml(task.audio_url || "")}" data-node-title="${escapeHtml(`${task.kind || "task"} · ${task.id || ""}`)}"><div><strong>${escapeHtml(task.kind || "task")}</strong> <small>${escapeHtml(task.id || "")}</small><br><small>${escapeHtml(task.stage || "")}${task.error ? ` · ${escapeHtml(task.error)}` : ""}</small></div><small class="${task.status === "done" ? "ok" : "bad"}">${task.status === "done" ? "完成" : "失败"}</small></button>`).join("")
      : `<div class="node-empty">暂无任务</div>`;
    $$("#nodeRecent [data-node-job]").forEach((button) => {
      button.addEventListener("click", () => openNodeTask(button.dataset.nodeJob, button.dataset.nodeAudio, button.dataset.nodeTitle));
    });
  }

  async function openNodeTask(jobId, audioUrl, title) {
    const dialog = $("#nodeTaskDialog");
    if (!dialog) return;
    $("#nodeDialogTitle").textContent = title || "远端任务";
    const localId = jobId || "";
    const url = audioUrl || (localId ? `/api/jobs/${localId}/audio` : "");
    $("#nodeDialogMeta").textContent = localId ? `本地任务 ${localId}` : "该任务没有可用的本地音频";
    $("#nodeDialogAudio").src = url;
    $("#nodeDialogDownload").href = url;
    $("#nodeDialogDownload").hidden = !url;
    $("#nodeDialogMp3").href = localId ? `/api/jobs/${localId}/audio?format=mp3` : "";
    $("#nodeDialogMp3").hidden = !url;
    $("#nodeDialogLogs").textContent = "读取日志…";
    dialog.showModal();
    if (!localId) return;
    try {
      const payload = await api(`/api/jobs/${localId}/logs`);
      const entries = normalizeLogs(payload.logs);
      $("#nodeDialogLogs").textContent = entries.length
        ? entries.map((entry) => {
            const stamp = entry.t ? new Date(entry.t).toLocaleTimeString("zh-CN", { hour12: false }) : "--:--:--";
            return `${stamp}  ${entry.stage || ""}  ${entry.message || ""}`;
          }).join("\n")
        : "暂无任务日志";
    } catch (error) {
      $("#nodeDialogLogs").textContent = error.message;
    }
  }

  function bindNodeDialog() {
    $("#nodeDialogClose")?.addEventListener("click", () => $("#nodeTaskDialog").close());
    $("#nodeTaskDialog")?.addEventListener("click", (event) => {
      if (event.target === $("#nodeTaskDialog")) $("#nodeTaskDialog").close();
    });
  }

  async function exitNodeMode() {
    if (!confirm("退出算力节点模式并恢复本地操作？")) return;
    try {
      await api("/api/relay/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: false }),
      });
      state.nodeMode = false;
      setNodeMode(false);
      await loadSystem();
      await loadRelay(true);
      toast("已退出算力节点模式");
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function bindNodeMode() {
    $("#nodeExit")?.addEventListener("click", exitNodeMode);
  }

  function bindRelay() {
    $("#relayUseCurrent")?.addEventListener("click", () => {
      $("#relayLocalUrl").value = location.origin;
      toast(`本地地址设为 ${location.origin}`);
    });
    $("#relaySave")?.addEventListener("click", async () => {
      try { await saveRelay(); } catch (error) { toast(error.message, "error"); }
    });
    $("#relayTest")?.addEventListener("click", testRelay);
    $("#relayStart")?.addEventListener("click", async () => {
      try {
        $("#relayEnabled").checked = true;
        await saveRelay(true);
        const data = await api("/api/relay/start", { method: "POST" });
        renderRelay(data.relay, true);
        toast("Agent 已启动", "success");
      } catch (error) { toast(error.message, "error"); }
    });
    $("#relayStop")?.addEventListener("click", async () => {
      try {
        const data = await api("/api/relay/stop", { method: "POST" });
        $("#relayEnabled").checked = false;
        renderRelay(data.relay, true);
        toast("Agent 已停止");
      } catch (error) { toast(error.message, "error"); }
    });
    if (relayPoll) clearInterval(relayPoll);
    relayPoll = setInterval(() => loadRelay(false), 5000);
  }

  /* ------------------------------------------------------------- preferences */
  function savePreferences() {
    const prefs = {
      device: currentDevice(),
      f0: currentF0(),
      runs: $("#runs").value,
      f0Method: $("#f0Method").value,
      model: $("#modelSelect").value,
      mode: state.keepAccompaniment ? "song" : "vocal",
      segmentSeconds: $("#segmentSeconds").value,
      segmentAction: $("#segmentAction").value,
    };
    try { localStorage.setItem("easyrvc.prefs", JSON.stringify(prefs)); } catch { /* ignore */ }
  }

  function currentModelId() {
    return $("#modelSelect")?.value || "feiyu";
  }

  function modelRecommended(modelId = currentModelId()) {
    const model = state.models.find((item) => item.id === modelId);
    const rec = model?.recommended || {};
    return {
      pitch: Number(rec.pitch ?? 0),
      indexRate: Number(rec.index_rate ?? 0.3),
      protect: Number(rec.protect ?? 0.33),
      rmsMix: Number(rec.rms_mix ?? 1.0),
    };
  }

  function applyModelParams(modelId = currentModelId(), announce = false) {
    const saved = state.modelPrefs[modelId];
    const params = saved || modelRecommended(modelId);
    $("#pitch").value = String(params.pitch);
    $("#indexRate").value = String(params.indexRate);
    $("#protect").value = String(params.protect);
    $("#rmsMix").value = String(params.rmsMix);
    updateSliderLabels();
    const hint = $("#presetHint");
    if (hint) {
      hint.textContent = saved ? "自定义参数（按模型记忆）" : "模型推荐参数";
      hint.classList.toggle("is-custom", Boolean(saved));
    }
    if (announce) {
      const model = state.models.find((item) => item.id === modelId);
      toast(`${model?.short_name || modelId}：${saved ? "已载入自定义参数" : "已应用模型推荐参数"}`);
    }
  }

  function rememberModelParams() {
    const modelId = currentModelId();
    state.modelPrefs[modelId] = {
      pitch: Number($("#pitch").value),
      indexRate: Number($("#indexRate").value),
      protect: Number($("#protect").value),
      rmsMix: Number($("#rmsMix").value),
    };
    try {
      localStorage.setItem("easyrvc.modelParams", JSON.stringify(state.modelPrefs));
    } catch { /* ignore */ }
    const hint = $("#presetHint");
    if (hint) {
      hint.textContent = "自定义参数（按模型记忆）";
      hint.classList.add("is-custom");
    }
  }

  function restorePreferences() {
    let prefs = {};
    try { prefs = JSON.parse(localStorage.getItem("easyrvc.prefs") || "{}"); } catch { prefs = {}; }
    if (prefs.device === "gpu" && !state.system?.runtime?.gpu?.available) prefs.device = "cpu";
    setDevice(prefs.device === "cpu" ? "cpu" : "gpu", false);
    if (prefs.f0 === "gpu" && currentDevice() === "gpu") setF0("gpu", false);
    else setF0("cpu", false);
    if (prefs.runs !== undefined) $("#runs").value = prefs.runs;
    if (prefs.f0Method && !$(`#f0Method option[value="${prefs.f0Method}"]`)?.disabled) $("#f0Method").value = prefs.f0Method;
    if (prefs.model && state.models.some((m) => m.id === prefs.model && m.ready)) $("#modelSelect").value = prefs.model;
    if (prefs.segmentSeconds !== undefined) $("#segmentSeconds").value = prefs.segmentSeconds;
    if (prefs.segmentAction !== undefined) $("#segmentAction").value = prefs.segmentAction;
    updateSegmentHint();
    setMode(prefs.mode === "vocal" ? "vocal" : "song", false);
    applyModelParams(currentModelId());
    updateF0Buttons();
  }

  function updateActiveModelInfo() {
    const modelSelect = $("#modelSelect");
    const active = state.models.find((m) => m.id === modelSelect.value) || state.models.find((m) => m.ready);
    const modelState = $("#modelState");
    if (!modelState) return;
    modelState.classList.remove("is-good", "is-bad");
    if (active?.ready) {
      modelState.classList.add("is-good");
      modelState.innerHTML = `<span class="mini-dot"></span> 就绪 · ${active.checkpoint?.sample_rate || active.sample_rate || 40000} Hz · ${active.checkpoint?.version || "v2"}`;
      if ($("#modelBadge")) $("#modelBadge").textContent = (active.checkpoint?.version || "v2").toUpperCase();
    } else {
      modelState.classList.add("is-bad");
      modelState.innerHTML = `<span class="mini-dot"></span> 权重未就绪`;
      if ($("#modelBadge")) $("#modelBadge").textContent = "—";
    }
    if (active?.source && $("#modelSource")) $("#modelSource").href = active.source;
    if ($("#modelDescription")) $("#modelDescription").textContent = active?.description || "";
    const rec = active?.recommended;
    if ($("#modelPreset")) {
      $("#modelPreset").textContent = rec
        ? `推荐：索引 ${Number(rec.index_rate).toFixed(2)} · 保护 ${Number(rec.protect).toFixed(2)} · RMS ${Number(rec.rms_mix).toFixed(2)}`
        : "推荐参数 —";
    }
  }

  function setMode(mode, persist = true) {
    if (mode === "song" && state.system && !state.system.separation?.ready) mode = "vocal";
    state.keepAccompaniment = mode !== "vocal";
    $$("#modeSeg .seg").forEach((seg) => {
      seg.classList.toggle("is-active", seg.dataset.mode === (state.keepAccompaniment ? "song" : "vocal"));
    });
    const hint = $("#modeHint");
    if (hint) {
      const ready = state.system?.separation?.ready;
      if (state.keepAccompaniment) {
        hint.textContent = ready
          ? "Demucs 分离人声与伴奏，转换后自动混回原伴奏。"
          : "Demucs 人声分离未就绪；请先下载分离模型，或切换为纯人声。";
      } else {
        hint.textContent = "直接把输入当作干声转换；已有伴奏的歌曲会丢失 BGM。";
      }
    }
    if (persist) savePreferences();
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

  function updateSegmentHint() {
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
      $("#segmentHint").textContent = "长音频会优先在低能量处切开，逐段转换后合并；可选同时保留每段文件。";
    }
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
    $("#modeSeg").addEventListener("click", (event) => {
      const button = event.target.closest(".seg");
      if (!button) return;
      setMode(button.dataset.mode);
    });
    ["#pitch", "#indexRate", "#protect", "#rmsMix"].forEach((selector) => {
      $(selector).addEventListener("input", () => {
        updateSliderLabels();
        rememberModelParams();
      });
    });
    ["#runs", "#f0Method"].forEach((selector) => $(selector).addEventListener("change", savePreferences));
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
      delete state.modelPrefs[currentModelId()];
      try { localStorage.setItem("easyrvc.modelParams", JSON.stringify(state.modelPrefs)); } catch { /* ignore */ }
      applyModelParams(currentModelId());
      $("#runs").value = DEFAULTS.runs;
      const rmvpeReady = state.system?.runtime?.assets?.rmvpe?.ready;
      $("#f0Method").value = rmvpeReady ? DEFAULTS.f0Method : "yin";
      savePreferences();
      toast("已恢复该模型的推荐参数");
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

  /* ------------------------------------------------------------- separation */
  function bindSeparation() {
    const drop = $("#sepDropzone");
    const input = $("#sepFileInput");
    if (!drop || !input) return;
    drop.addEventListener("click", () => input.click());
    drop.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); input.click(); }
    });
    ["dragenter", "dragover"].forEach((name) => drop.addEventListener(name, (event) => {
      event.preventDefault();
      drop.classList.add("is-drag");
    }));
    ["dragleave", "drop"].forEach((name) => drop.addEventListener(name, (event) => {
      event.preventDefault();
      drop.classList.remove("is-drag");
    }));
    drop.addEventListener("drop", (event) => {
      const file = event.dataTransfer?.files?.[0];
      if (file) handleSepFile(file);
    });
    input.addEventListener("change", () => {
      if (input.files?.[0]) handleSepFile(input.files[0]);
      input.value = "";
    });
    $("#sepRemove")?.addEventListener("click", clearSepFile);
    $$("#sepDeviceSeg .seg").forEach((seg) => seg.addEventListener("click", () => {
      if (seg.disabled) return;
      $$("#sepDeviceSeg .seg").forEach((item) => item.classList.toggle("is-active", item === seg));
    }));
    $("#sepBtn")?.addEventListener("click", startSeparation);
  }

  async function handleSepFile(file) {
    const problem = validateFile(file);
    if (problem) { toast(problem, "error"); return; }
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

  function clearSepFile(showDrop = true) {
    if (state.sepUrl) URL.revokeObjectURL(state.sepUrl);
    state.sepFile = null;
    state.sepUrl = null;
    if (showDrop) {
      $("#sepDropzone").hidden = false;
      $("#sepFileCard").hidden = true;
      clearCanvas($("#sepInputWave"));
    }
  }

  function sepDevice() {
    return $('#sepDeviceSeg .seg.is-active')?.dataset.device || currentDevice();
  }

  async function startSeparation() {
    if (state.sepBusy) return;
    if (!state.sepFile) { toast("请先选择歌曲", "error"); return; }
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
        await new Promise((resolve) => setTimeout(resolve, 900));
        state.sepJob = await api(`/api/jobs/${state.sepJob.id}`);
        const progress = Number(state.sepJob.progress || 0);
        $("#sepFill").style.width = `${Math.max(2, progress * 100)}%`;
        $("#sepPercent").textContent = `${Math.round(progress * 100)}%`;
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
    ].map(([label, value]) => `<div class="metric"><span>${label}</span><strong>${value}</strong></div>`).join("");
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
    form.append("keep_accompaniment", state.keepAccompaniment ? "true" : "false");
    form.append("segment_seconds", $("#segmentSeconds").value);
    form.append("segment_action", $("#segmentAction").value);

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
        toast("转换完成", "success");
        loadResearch();
        loadRecentSidebar();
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
    if (normalizeLogs(job.logs).length) {
      renderServerLogs(job.logs);
    } else if (job.stage && job.stage !== state.lastStage) {
      addLog(job.stage);
      state.lastStage = job.stage;
    }
    setStepper(progress, job.stage);
    if (job.status === "running") {
      $("#progressTitle").textContent = currentDevice() === "gpu" ? "GPU 正在雕琢声音…" : "CPU 正在慢慢雕琢…";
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

  function normalizeLogs(logs) {
    if (!Array.isArray(logs)) return [];
    return logs.map((entry) => (typeof entry === "string" ? { message: entry, stage: "log" } : entry));
  }

  function renderServerLogs(logs) {
    const lines = $("#consoleLines");
    if (!lines) return;
    const entries = normalizeLogs(logs);
    if ($("#logCount")) $("#logCount").textContent = String(entries.length);
    lines.innerHTML = entries.map((entry) => {
      const stamp = entry.t ? new Date(entry.t).toLocaleTimeString("zh-CN", { hour12: false }) : "--:--:--";
      const level = entry.level && entry.level !== "info" ? ` log-${entry.level}` : "";
      return `<div><time>${stamp}</time><em>${escapeHtml(entry.stage || "")}</em><span class="${level.trim()}">${escapeHtml(entry.message || "")}</span></div>`;
    }).join("");
    lines.scrollTop = lines.scrollHeight;
  }

  function addLog(message) {
    if (!message) return;
    state.logs.push(message);
    if (state.logs.length > 60) state.logs.shift();
    const lines = $("#consoleLines");
    if (!lines) return;
    lines.innerHTML = state.logs.map((line) => `<div><time>--:--:--</time><em>local</em><span>${escapeHtml(line)}</span></div>`).join("");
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
  function renderResultLogs(logs) {
    const entries = normalizeLogs(logs);
    const box = $("#resultLogLines");
    const block = $("#resultConsole");
    if (!box || !block) return;
    block.hidden = !entries.length;
    if (!entries.length) return;
    if ($("#resultLogCount")) $("#resultLogCount").textContent = String(entries.length);
    box.innerHTML = entries.map((entry) => {
      const stamp = entry.t ? new Date(entry.t).toLocaleTimeString("zh-CN", { hour12: false }) : "--:--:--";
      return `<div><time>${stamp}</time><em>${escapeHtml(entry.stage || "")}</em><span class="${entry.level === "error" ? "log-error" : ""}">${escapeHtml(entry.message || "")}</span></div>`;
    }).join("");
    box.scrollTop = box.scrollHeight;
  }

  function renderResult(job) {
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
      ["总耗时", fmt.sec(total), metrics.keep_accompaniment ? "含分离 + 混音" : `${metrics.runs || 1} run${Number(metrics.runs || 1) > 1 ? "s" : ""}`],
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
    $("#metricsGrid").innerHTML = values.map(([label, value, sub]) => `
      <div class="metric"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong><small>${escapeHtml(sub)}</small></div>
    `).join("");

    $("#resultFootnote").textContent = `${metrics.model_label || "Feiyu"} · ${String(metrics.device || job.device).toUpperCase()} · ${metrics.audio_duration_s || "?"}s 输入 · ${metrics.output_sr || 40000} Hz ${metrics.keep_accompaniment ? "立体声 + 伴奏" : "单声道"} 输出`;
    renderResultLogs(job.logs);

    state.outputPeaks = metrics.waveform || null;
    $("#resultPanel").hidden = false;
    requestAnimationFrame(() => {
      if (state.outputPeaks) drawPeaks($("#resultWave"), state.outputPeaks, "#2dd4bf");
      drawOriginalFromUrl(inputUrl);
      $("#resultPanel").scrollIntoView({ behavior: "smooth", block: "start" });
    });

    const segments = job.segments || metrics.segment_files || [];
    const segmentBlock = $("#segmentBlock");
    if (segments.length) {
      segmentBlock.hidden = false;
      $("#segmentList").innerHTML = segments.map((segment) => `
        <div class="segment-item">
          <span>SEG ${String(segment.index).padStart(2, "0")} · ${fmt.sec(segment.duration, 1)}</span>
          <a href="${segment.audio_url || `/api/jobs/${job.id}/segments/${segment.index}/audio`}" download>下载 ↓</a>
        </div>`).join("");
    } else {
      segmentBlock.hidden = true;
    }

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

  /* ------------------------------------------------------------- TTS */
  function populateModelSelects() {
    const ready = state.models.filter((model) => model.ready);
    for (const selector of ["#ttsModel"]) {
      const select = $(selector);
      if (!select) continue;
      const current = select.value;
      select.innerHTML = ready.map((model) => `<option value="${model.id}">${escapeHtml(model.name)} · ${escapeHtml(model.version)}</option>`).join("");
      if (ready.some((model) => model.id === current)) select.value = current;
      else if (ready.some((model) => model.id === "feiyu")) select.value = "feiyu";
    }
    if ($("#rtModel")) applyRealtimePreset();
  }

  function loadTtsVoices() {
    const select = $("#ttsVoice");
    if (!select) return;
    const info = state.system?.tts;
    if (!info) return;
    if (select.options.length && select.dataset.loaded === "1") return;
    const voices = info.voices || [];
    select.innerHTML = voices.map((voice) => `<option value="${voice.id}">${voice.name}</option>`).join("");
    select.dataset.loaded = "1";
    const edge = $("#ttsEngine option[value=edge]");
    const sapi = $("#ttsEngine option[value=sapi]");
    if (edge) edge.disabled = !info.edge;
    if (sapi) sapi.disabled = !info.sapi;
    if (!info.edge && info.sapi) $("#ttsEngine").value = "sapi";
  }

  function setTtsDevice(device) {
    $$("#ttsDeviceSeg .seg").forEach((seg) => seg.classList.toggle("is-active", seg.dataset.device === device));
    const gpu = $('#ttsF0Seg [data-f0="gpu"]');
    const available = Boolean(state.system?.runtime?.gpu?.available);
    if (gpu) gpu.disabled = device === "cpu" || !available;
    if (device === "cpu") $$("#ttsF0Seg .seg").forEach((seg) => seg.classList.toggle("is-active", seg.dataset.f0 === "cpu"));
  }

  function bindTts() {
    $("#ttsText").addEventListener("input", () => {
      $("#ttsCount").textContent = `${$("#ttsText").value.length} / 1200`;
    });
    $("#ttsPitch").addEventListener("input", () => { $("#ttsPitchValue").textContent = $("#ttsPitch").value; });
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

  async function startTts() {
    if (state.ttsBusy) return;
    const text = $("#ttsText").value.trim();
    if (!text) { toast("先输入要说的文字", "error"); return; }
    if (!state.system?.models?.feiyu?.ready) { toast("模型未就绪", "error"); return; }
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
      state.ttsTimer = setTimeout(() => pollTts(jobId), 700);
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
    const m = job.metrics || {};
    const url = job.audio_url || `/api/jobs/${job.id}/audio`;
    $("#ttsAudio").src = url;
    $("#ttsDownloadWav").href = url;
    $("#ttsDownloadMp3").href = `/api/jobs/${job.id}/audio?format=mp3`;
    $("#ttsStatusLabel").textContent = "COMPLETE";
    const metrics = [
      ["总耗时", fmt.sec(m.total_s ?? job.elapsed)],
      ["RTF", fmt.rtf(m.rtf)],
      ["音色推理", fmt.sec(m.inference_seconds, 2)],
      ["峰值显存", fmt.mb(m.peak_vram_mb)],
    ];
    $("#ttsMetrics").innerHTML = metrics.map(([k, v]) => `<div class="metric"><span>${k}</span><strong>${v}</strong></div>`).join("");
    const params = job.params || {};
    $("#ttsEcho").textContent = `${m.model_label || job.model_label || "Feiyu"} · ${params.tts_engine || "TTS"} · ${params.tts_voice || ""} · ${deviceLabel(m.device || job.device)} · ${params.tts_text || ""}`;
    $("#ttsResult").hidden = false;
    $("#ttsStatusLabel").textContent = "COMPLETE";
  }

  function deviceLabel(device) {
    return device === "gpu" ? "GPU" : "CPU";
  }

  /* ------------------------------------------------------------- realtime */
  // TODO(realtime): 变声器质量未达标，当前从 UI 移除。后端 app/realtime.py
  // 仍保留作实验代码；重新设计分块/上下文/延迟后再接入，不要直接恢复 UI。
  async function loadRealtimeDevices() {
    try {
      const info = await api("/api/realtime/devices");
      const input = $("#rtInput");
      const output = $("#rtOutput");
      if (!info.available) {
        $("#rtDeviceState").textContent = "音频设备不可用";
        return;
      }
      input.innerHTML = info.inputs.map((d) => `<option value="${d.index}" ${d.index === info.default_input ? "selected" : ""}>${escapeHtml(d.name)} · ${escapeHtml(d.hostapi)}</option>`).join("") || "<option>无输入设备</option>";
      output.innerHTML = info.outputs.map((d) => `<option value="${d.index}" ${d.index === info.default_output ? "selected" : ""}>${escapeHtml(d.name)} · ${escapeHtml(d.hostapi)}</option>`).join("") || "<option>无输出设备</option>";
      $("#rtDeviceState").textContent = "已检测";
    } catch (error) {
      $("#rtDeviceState").textContent = "检测失败";
      toast(error.message, "error");
    }
  }

  function applyRealtimePreset() {
    const preset = modelRecommended($("#rtModel").value || "feiyu");
    $("#rtPitch").value = String(preset.pitch);
    $("#rtIndex").value = String(preset.indexRate);
    $("#rtProtect").value = String(preset.protect);
    $("#rtPitchValue").textContent = $("#rtPitch").value;
    $("#rtIndexValue").textContent = Number($("#rtIndex").value).toFixed(2);
    $("#rtProtectValue").textContent = Number($("#rtProtect").value).toFixed(2);
  }

  function bindRealtime() {
    if (!$("#rtStart")) return; // UI removed; see TODO above.
    $("#rtModel").addEventListener("change", applyRealtimePreset);
    $("#rtPitch").addEventListener("input", () => { $("#rtPitchValue").textContent = $("#rtPitch").value; });
    $("#rtIndex").addEventListener("input", () => { $("#rtIndexValue").textContent = Number($("#rtIndex").value).toFixed(2); });
    $("#rtProtect").addEventListener("input", () => { $("#rtProtectValue").textContent = Number($("#rtProtect").value).toFixed(2); });
    $("#rtDeviceSeg").addEventListener("click", (event) => {
      const button = event.target.closest(".seg");
      if (!button) return;
      $$("#rtDeviceSeg .seg").forEach((seg) => seg.classList.toggle("is-active", seg === button));
      const gpu = $('#rtF0Seg [data-f0="gpu"]');
      if (gpu) gpu.disabled = button.dataset.device === "cpu" || !state.system?.runtime?.gpu?.available;
      if (button.dataset.device === "cpu") $$("#rtF0Seg .seg").forEach((seg) => seg.classList.toggle("is-active", seg.dataset.f0 === "cpu"));
    });
    $("#rtF0Seg").addEventListener("click", (event) => {
      const button = event.target.closest(".seg");
      if (!button || button.disabled) return;
      $$("#rtF0Seg .seg").forEach((seg) => seg.classList.toggle("is-active", seg === button));
    });
    $("#rtStart").addEventListener("click", startRealtime);
    $("#rtStop").addEventListener("click", stopRealtime);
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
      const status = await api("/api/realtime/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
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
    try { await api("/api/realtime/stop", { method: "POST" }); } catch { /* ignore */ }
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

  /* ------------------------------------------------------------- recent */
  async function loadRecentSidebar() {
    const box = $("#recentList");
    if (!box) return;
    try {
      const payload = await api("/api/history?limit=5");
      const jobs = (payload.jobs || []).filter((job) => job.status === "done");
      if (!jobs.length) {
        box.innerHTML = `<div class="empty-note">暂无记录</div>`;
        return;
      }
      box.innerHTML = jobs.map((job) => `
        <div class="recent-item" data-job="${job.id}">
          <div><strong>${escapeHtml(job.input_name || "audio")}</strong><small>${escapeHtml(job.model_label || "Feiyu")} · ${fmt.time(job.created_at)}</small></div>
          <div style="text-align:right"><small>${fmt.rtf(job.metrics?.rtf)}</small><small>${String(job.device).toUpperCase()}</small></div>
        </div>`).join("");
      box.querySelectorAll(".recent-item").forEach((row) => {
        row.addEventListener("click", () => openRecent(row.dataset.job));
      });
    } catch {
      box.innerHTML = `<div class="empty-note">读取失败</div>`;
    }
  }

  async function openRecent(jobId) {
    try {
      const job = await api(`/api/jobs/${jobId}`);
      state.job = job;
      state.outputPeaks = null;
      $("#progressPanel").hidden = true;
      renderResult(job);
      activateTab("convert");
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (error) {
      toast(error.message, "error");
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
    const styles = getComputedStyle(document.documentElement);
    const colorFaint = styles.getPropertyValue("--faint").trim() || "#8a887c";
    const colorGpu = styles.getPropertyValue("--accent").trim() || "#b84c2f";
    const colorCpu = styles.getPropertyValue("--secondary").trim() || "#2f6b5f";
    if (!canvas) return;
    const { ctx, width, height } = setupCanvas(canvas);
    const data = records.filter((r) => r.metrics?.rtf).slice(0, 20).reverse();
    if (!data.length) {
      ctx.fillStyle = colorFaint;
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
    ctx.fillStyle = colorFaint;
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
      ctx.fillStyle = job.device === "gpu" ? colorGpu : colorCpu;
      ctx.globalAlpha = 0.85;
      ctx.fillRect(x, y, Math.max(2, barW * 0.6), barH);
      ctx.globalAlpha = 1;
    });
    ctx.fillStyle = colorFaint;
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
        <h4>运行日志</h4>
        <div class="job-log">${normalizeLogs(job.logs).map((entry) => {
          const stamp = entry.t ? new Date(entry.t).toLocaleTimeString("zh-CN", { hour12: false }) : "--:--:--";
          return `<div class="${entry.level === "error" ? "log-error" : ""}"><span class="log-time">${stamp}</span> <span class="log-stage">${escapeHtml(entry.stage || "")}</span> ${escapeHtml(entry.message || "")}</div>`;
        }).join("") || "—"}</div>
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
    bindTheme();
    bindAuth();
    bindModelImport();
    bindRelay();
    bindNodeMode();
    bindNodeDialog();
    bindDebugLogs();
    bindControls();
    bindSeparation();
    bindFileInput();
    bindResearch();
    bindTts();
    bindRealtime();
    updateSliderLabels();
    drawPlaceholder($("#inputWave"), "#38bdf8");
    await loadAuth();
    if (state.auth.enabled && !state.auth.authenticated) {
      showLogin();
      return;
    }
    const relay = await loadRelay(true);
    if (relay?.node_mode) {
      setNodeMode(true);
      return;
    }
    await loadSystem();
    try {
      const stats = await api("/api/stats");
      $("#tabCount").textContent = String(stats.total || 0);
    } catch { /* ignore */ }
    loadRecentSidebar();
    setInterval(() => {
      if (document.querySelector('#tab-research.is-active')) loadStats();
    }, 30000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
