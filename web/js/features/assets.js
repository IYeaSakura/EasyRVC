/* 推荐组件下载：设置 → 音色模型 里的那张清单。

   后端一次只跑一个下载线程（app/downloads.py），前端只负责显示进度：
   下载中每 1.2 秒拉一次状态，结束后刷新模型列表，新权重立刻出现在下拉框。 */

import { api, postJson, reasonText } from "../core/api.js";
import { $, $$, escapeHtml } from "../core/dom.js";
import { toast } from "../core/toast.js";
import { loadSystem } from "./system.js";

const POLL_MS = 1200;

const CHIPS = {
  installed: ["is-on", "已安装"],
  downloading: ["is-busy", "下载中"],
  verifying: ["is-busy", "校验中"],
  queued: ["", "排队中"],
  error: ["is-err", "失败"],
  cancelled: ["", "已取消"],
  idle: ["", "待下载"],
};

let snapshot = null;
let timer = null;
let wasRunning = false;

function asset(id) {
  return (snapshot?.assets || []).find((item) => item.id === id);
}

function detailText(item) {
  if (item.state === "downloading") {
    const speed = item.speed_label ? ` · ${item.speed_label}` : "";
    return `${item.message || ""}${speed}`.trim();
  }
  if (item.state === "verifying") return item.message || "校验 SHA-256…";
  if (item.state === "error") return item.message || "下载失败";
  return `${item.size_label} · ${item.note || ""}`;
}

function row(item) {
  const [chipClass, chipText] =
    CHIPS[item.state] || CHIPS.idle;
  const percent = item.percent || 0;
  const busy = ["downloading", "verifying", "queued"].includes(item.state);
  const label = item.state === "error" || item.state === "cancelled" ? "重试" : "下载";
  return `<div class="asset-row" data-asset-row="${item.id}">
    <div class="asset-main">
      <div class="asset-title">
        <strong>${escapeHtml(item.label)}</strong>
        <span class="asset-chip ${chipClass}">${escapeHtml(
          busy && item.state === "downloading" ? `${chipText} ${percent.toFixed(0)}%` : chipText,
        )}</span>
      </div>
      <small class="asset-detail">${escapeHtml(detailText(item))}</small>
    </div>
    ${
      item.installed
        ? ""
        : `<button class="ghost-btn asset-btn" type="button" data-asset-get="${item.id}">${label}</button>`
    }
    <div class="asset-track" ${busy ? "" : "hidden"}><i style="width:${percent}%"></i></div>
  </div>`;
}

function render() {
  const box = $("#settingsAssets");
  if (!box) return;
  const assets = snapshot?.assets || [];
  box.innerHTML = assets.length
    ? assets.map((item) => row(item)).join("")
    : `<p class="muted">没有可下载的组件。</p>`;
  for (const button of $$("[data-asset-get]")) {
    button.addEventListener("click", () => start([button.dataset.assetGet]));
  }

  const missing = snapshot?.missing || [];
  const note = $("#assetsNote");
  if (note) {
    note.textContent = missing.length
      ? `缺失 ${missing.length} 项`
      : assets.length
        ? "全部就绪"
        : "—";
  }
  const download = $("#assetsDownload");
  if (download) {
    download.disabled = Boolean(snapshot?.running) || !missing.length;
    download.querySelector(".convert-btn-main").textContent = missing.length
      ? `下载缺失项（${missing.length}）`
      : "都已安装";
  }
  const cancel = $("#assetsCancel");
  if (cancel) cancel.hidden = !snapshot?.running;

  const status = $("#assetsStatus");
  if (status) {
    if (snapshot?.running && snapshot.current) {
      const item = asset(snapshot.current);
      status.textContent = item ? `正在下载 ${item.label}` : "正在下载…";
    } else if (snapshot && !missing.length) {
      status.textContent = "";
    }
  }
}

function schedule() {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
  if (snapshot?.running) timer = setInterval(() => loadAssets(), POLL_MS);
}

export async function loadAssets({ quiet = false } = {}) {
  try {
    const payload = await api("/api/models/assets");
    snapshot = payload;
    render();
    const running = Boolean(payload.running);
    if (wasRunning && !running) {
      const failed = (payload.assets || []).filter((item) => item.state === "error");
      if (failed.length) {
        toast(`有 ${failed.length} 项下载失败，可单项重试`, "error");
      } else {
        toast("组件已就绪，模型列表已刷新", "success");
        loadSystem();
      }
    }
    wasRunning = running;
    schedule();
    return payload;
  } catch (error) {
    if (!quiet) {
      const box = $("#settingsAssets");
      if (box) {
        box.innerHTML = `<p class="creds-result is-error">读取失败：${escapeHtml(
          reasonText(error, "接口不可用，请重启服务"),
        )}</p>`;
      }
    }
    return null;
  }
}

async function start(ids) {
  try {
    snapshot = await postJson("/api/models/assets/download", ids ? { ids } : {});
    render();
    schedule();
  } catch (error) {
    toast(reasonText(error, "下载启动失败"), "error");
  }
}

async function cancel() {
  try {
    snapshot = await postJson("/api/models/assets/cancel", {});
    toast("已取消，下次会从断点继续");
    render();
    schedule();
  } catch (error) {
    toast(reasonText(error, "取消失败"), "error");
  }
}

export function bindAssets() {
  if (!$("#settingsAssets")) return;
  $("#assetsDownload")?.addEventListener("click", () => start(null));
  $("#assetsCancel")?.addEventListener("click", cancel);
}
