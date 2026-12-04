/* 设置页：左侧分区导航 + 各面板的摘要信息。

   面板内容是静态 HTML（这样刷新页面不会丢表单状态），这里只负责：
   切换分区、渲染动态摘要（模型 / 音源 / 运行环境）、把跨页按钮接上。 */

import { $, $$, escapeHtml } from "../core/dom.js";
import { state } from "../core/state.js";
import { activateTab } from "../nav.js";
import { openCredentials } from "./songs.js";

const SECTION_KEY = "easyrvc.settingsSection";
const SECTIONS = ["start", "models", "songs", "relay", "system", "advanced", "about"];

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
  $("#settingsSongCreds")?.addEventListener("click", openCredentials);
  $("#settingsGotoConvert")?.addEventListener("click", () => activateTab("convert"));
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
  // 切回新手档时，正停在「接口与调试」的话回到起步，避免看到空面板
  document.addEventListener("easyrvc:level", (event) => {
    if (event.detail?.level === "expert") return;
    const active = $$("#settingsNav [data-section]").find((b) => b.classList.contains("is-active"));
    if (active?.dataset.section === "advanced") openSettingsSection("start");
  });
}
