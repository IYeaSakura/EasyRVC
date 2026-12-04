/* 设置页：左侧分区导航 + 各面板的摘要信息。

   面板内容是静态 HTML（这样刷新页面不会丢表单状态），这里只负责：
   切换分区、渲染动态摘要（模型 / 音源 / 运行环境）、把跨页按钮接上。 */

import { api, postJson, putJson, reasonText } from "../core/api.js";
import { $, $$, escapeHtml } from "../core/dom.js";
import { toast } from "../core/toast.js";
import { state } from "../core/state.js";
import { activateTab } from "../nav.js";

const SECTION_KEY = "easyrvc.settingsSection";
const SECTIONS = [
  "start",
  "models",
  "songs",
  "relay",
  "system",
  "tools",
  "storage",
  "advanced",
  "about",
];

export function openSettingsSection(name, { persist = true } = {}) {
  const target = SECTIONS.includes(name) ? name : "start";
  for (const button of $$("#settingsNav [data-section]")) {
    button.classList.toggle("is-active", button.dataset.section === target);
  }
  for (const panel of $$("[data-settings-panel]")) {
    panel.hidden = panel.dataset.settingsPanel !== target;
  }
  if (persist) {
    try {
      localStorage.setItem(SECTION_KEY, target);
    } catch {
      /* storage may be disabled */
    }
  }
  return target;
}

/* --------------------------------------------------------------- 摘要渲染 */
function item(label, value, hint = "") {
  return `<div class="overview-item"><span>${escapeHtml(label)}</span><strong>${escapeHtml(String(value))}</strong>${
    hint ? `<small>${escapeHtml(hint)}</small>` : ""
  }</div>`;
}

function renderOverview() {
  const box = $("#settingsOverview");
  if (!box) return;
  const system = state.system;
  const gpu = system?.runtime?.gpu || {};
  const models = state.models || [];
  const ready = models.filter((model) => model.ready).length;
  const sources = state.songs.sources || [];
  const enabled = sources.filter((source) => source.enabled !== false).length;

  if (!system) {
    box.innerHTML = `<p class="muted">后端还没连上，稍后会自动刷新。</p>`;
    return;
  }
  box.innerHTML = [
    item("音色模型", `${ready} / ${models.length}`, ready ? "可用的模型数量" : "还没有可用模型"),
    item("推理设备", gpu.available ? "GPU" : "CPU", gpu.available ? gpu.name || "CUDA" : `${system.runtime?.cpu_count || "?"} 线程`),
    item("人声分离", system.separation?.ready ? "就绪" : "未就绪", system.separation?.ready ? "Demucs htdemucs" : "歌曲模式会自动退回纯人声"),
    item("取歌音源", `${enabled} / ${sources.length || 5}`, sources.length ? "已启用的平台" : "取歌可能未开启"),
  ].join("");
}

function renderModels() {
  const box = $("#settingsModels");
  const label = $("#settingsModelState");
  if (!box) return;
  const models = state.models || [];
  if (label) label.textContent = `${models.filter((m) => m.ready).length} 个就绪`;
  if (!models.length) {
    box.innerHTML = `<p class="muted">没有扫描到模型。把 RVC v2 的 .pth 放到 models/ 下，或用下面的表单导入。</p>`;
    return;
  }
  box.innerHTML = models
    .map((model) => {
      const bits = [model.version, model.checkpoint?.sample_rate ? `${Math.round(model.checkpoint.sample_rate / 1000)} kHz` : "", model.has_index ? "有 index" : "无 index"]
        .filter(Boolean)
        .join(" · ");
      return `<div class="overview-item ${model.ready ? "" : "is-off"}">
        <span>${escapeHtml(model.id)}</span>
        <strong>${escapeHtml(model.name || model.id)}</strong>
        <small>${escapeHtml(bits)}${model.ready ? "" : " · 缺少权重文件"}</small>
      </div>`;
    })
    .join("");
}

function renderSongSources() {
  const box = $("#settingsSongSources");
  const label = $("#settingsSongState");
  if (!box) return;
  const sources = state.songs.sources || [];
  const on = sources.filter((source) => source.enabled !== false).length;
  if (label) {
    label.textContent = state.songs.enabled ? `${on} 个音源可用` : "取歌已关闭";
  }
  if (!sources.length) {
    box.innerHTML = `<p class="muted">${
      state.songs.enabled ? "还没读取到音源，去「取歌」页刷新一次。" : "取歌已关闭（EASYRVC_SONG_FETCH=0）。"
    }</p>`;
    return;
  }
  box.innerHTML = sources
    .map((source) =>
      item(
        source.label || source.id,
        source.enabled === false ? "不可用" : "已启用",
        source.note || "",
      ),
    )
    .join("");
}

/* ------------------------------------------------------------ 保留策略 */
function mb(bytes) {
  const value = Number(bytes || 0);
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(0)} KB`;
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  return `${(value / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function renderRetention(data) {
  if (!data) return;
  if ($("#retentionDays")) $("#retentionDays").value = String(data.days ?? 7);
  if ($("#retentionMaxMb")) $("#retentionMaxMb").value = String(data.max_mb ?? 1024);
  const usage = $("#retentionUsage");
  if (usage) usage.textContent = `${data.jobs ?? 0} 条记录 · ${mb(data.bytes)}`;
}

export async function loadRetention() {
  try {
    renderRetention(await api("/api/settings/retention"));
  } catch (error) {
    const usage = $("#retentionUsage");
    if (usage) usage.textContent = reasonText(error, "读取失败");
  }
}

async function saveRetention() {
  const status = $("#retentionStatus");
  if (status) status.textContent = "保存中…";
  try {
    const payload = await putJson("/api/settings/retention", {
      days: Number($("#retentionDays").value || 0),
      max_mb: Number($("#retentionMaxMb").value || 0),
    });
    renderRetention(payload);
    const swept = payload.sweep || {};
    const text = swept.removed
      ? `已保存，清理 ${swept.removed} 条 · 释放 ${mb(swept.freed_bytes)}`
      : "已保存，当前没有超出限制的记录";
    if (status) status.textContent = text;
    toast(text, "success");
  } catch (error) {
    const message = reasonText(error, "保存失败");
    if (status) status.textContent = message;
    toast(message, "error");
  }
}

async function cleanupNow() {
  const status = $("#retentionStatus");
  try {
    const payload = await postJson("/api/history/cleanup", {});
    await loadRetention();
    const text = payload.removed
      ? `清理 ${payload.removed} 条 · 释放 ${mb(payload.freed_bytes)}`
      : "没有超出限制的记录";
    if (status) status.textContent = text;
    toast(text, "success");
  } catch (error) {
    toast(reasonText(error, "清理失败"), "error");
  }
}

export function refreshSettings() {
  renderOverview();
  renderModels();
  renderSongSources();
}

/* ------------------------------------------------------------------ binding */
export function bindSettings() {
  for (const button of $$("#settingsNav [data-section]")) {
    button.addEventListener("click", () => openSettingsSection(button.dataset.section));
  }
  $("#settingsGotoConvert")?.addEventListener("click", () => activateTab("convert"));
  $("#retentionSave")?.addEventListener("click", saveRetention);
  $("#retentionCleanup")?.addEventListener("click", cleanupNow);
  for (const id of ["#settingsGotoSongs", "#settingsOpenSongs"]) {
    $(id)?.addEventListener("click", () => activateTab("songs"));
  }
  let saved = "start";
  try {
    saved = localStorage.getItem(SECTION_KEY) || "start";
  } catch {
    /* ignore */
  }
  openSettingsSection(saved, { persist: false });
  // 系统信息可能在设置页之后才加载完，加载完补一次摘要
  document.addEventListener("easyrvc:system", refreshSettings);
  document.addEventListener("easyrvc:songs", renderSongSources);
  document.addEventListener("easyrvc:history", loadRetention);
  // 切回新手档时，正停在「接口与调试」的话回到起步，避免看到空面板
  document.addEventListener("easyrvc:level", (event) => {
    if (event.detail?.level === "expert") return;
    const active = $$("#settingsNav [data-section]").find((b) => b.classList.contains("is-active"));
    if (active?.dataset.section === "advanced") openSettingsSection("start");
  });
}
