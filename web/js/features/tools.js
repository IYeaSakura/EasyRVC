/* 外部工具：设置 → 外部工具。

   FFmpeg / yt-dlp 这类依赖原来写死在代码里，现在由后端 `app/tools.py` 统一
   发现（自定义路径 → 环境变量 → data/tools/bin → PATH → 常见位置），这里只负责：
   显示当前解析结果、测一个路径、保存覆盖、以及一键安装。 */

import { api, postJson, putJson, reasonText } from "../core/api.js";
import { $, $$, escapeHtml } from "../core/dom.js";
import { toast } from "../core/toast.js";

const POLL_MS = 1200;
const BUSY = ["starting", "downloading", "extracting", "installing"];

let snapshot = null;
let timer = null;
let wasRunning = false;

function tool(id) {
  return (snapshot?.tools || []).find((item) => item.id === id);
}

function statusChip(item) {
  const status = item.status || {};
  if (status.ok) return ["is-on", `可用 ${status.version || ""}`.trim()];
  const install = item.install || {};
  if (BUSY.includes(install.state)) return ["is-busy", "安装中"];
  if (install.state === "error") return ["is-err", "安装失败"];
  return ["is-err", "未找到"];
}

function installText(item) {
  const install = item.install || {};
  if (install.state === "downloading") {
    const speed = install.speed_label ? ` · ${install.speed_label}` : "";
    return `下载中 ${install.percent || 0}%${speed}`;
  }
  if (install.state === "extracting") return "解压中…";
  if (install.state === "installing") return install.message || "pip install…";
  if (install.state === "error") return install.error || "安装失败";
  if (install.state === "done") return install.message || "已安装";
  if (install.state === "cancelled") return "已取消";
  return "";
}

function row(item) {
  const [chipClass, chipText] = statusChip(item);
  const status = item.status || {};
  const install = item.install || {};
  const busy = BUSY.includes(install.state);
  const override = (snapshot?.paths || {})[item.id] || "";
  const placeholder = status.ok ? status.path : "留空则自动检测";
  const installLabel = status.ok ? "重装" : "自动安装";
  const note = item.kind === "python" ? item.help || "" : item.note;
  return `<div class="tool-row" data-tool-row="${item.id}">
    <div class="tool-head">
      <strong>${escapeHtml(item.label)}</strong>
      <span class="asset-chip ${chipClass}">${escapeHtml(chipText)}</span>
      ${status.source ? `<span class="creds-env">${escapeHtml(status.source)}</span>` : ""}
    </div>
    <small class="tool-note">${escapeHtml(note)}</small>
    <div class="tool-control">
      <input class="text-input" type="text" data-tool-path value="${escapeHtml(override)}"
        placeholder="${escapeHtml(placeholder)}" spellcheck="false" />
      <button class="ghost-btn" type="button" data-tool-test>测试</button>
      <button class="ghost-btn" type="button" data-tool-save>保存</button>
      <button class="convert-btn compact-btn" type="button" data-tool-install ${
        item.can_install && !busy ? "" : "disabled"
      }><span class="convert-btn-main">${escapeHtml(busy ? "安装中" : installLabel)}</span></button>
    </div>
    <div class="asset-track" ${busy ? "" : "hidden"}><i style="width:${install.percent || 0}%"></i></div>
    <p class="creds-result" data-tool-result>${escapeHtml(installText(item))}</p>
  </div>`;
}

function render() {
  const box = $("#toolsList");
  if (!box) return;
  const tools = snapshot?.tools || [];
  box.innerHTML = tools.length
    ? tools.map((item) => row(item)).join("")
    : `<p class="muted">没有登记任何外部工具。</p>`;

  for (const rowEl of $$("[data-tool-row]")) {
    const id = rowEl.dataset.toolRow;
    const input = rowEl.querySelector("[data-tool-path]");
    rowEl.querySelector("[data-tool-test]")?.addEventListener("click", () => test(id, input.value.trim()));
    rowEl.querySelector("[data-tool-save]")?.addEventListener("click", () => save(id, input.value.trim()));
    rowEl.querySelector("[data-tool-install]")?.addEventListener("click", () => install(id));
  }

  const platform = $("#toolsPlatform");
  if (platform) {
    const dir = snapshot?.bin_dir || "";
    platform.textContent = snapshot ? `${snapshot.platform} · ${dir}` : "—";
  }
  const cancel = $("#toolsCancel");
  if (cancel) cancel.hidden = !snapshot?.running;
  const status = $("#toolsStatus");
  if (status) {
    const current = snapshot?.current ? tool(snapshot.current) : null;
    status.textContent = snapshot?.running && current ? `正在安装 ${current.label}` : "";
  }
}

function setResult(id, html, kind = "") {
  const box = document.querySelector(`[data-tool-row="${id}"] [data-tool-result]`);
  if (!box) return;
  box.className = `creds-result${kind ? ` ${kind}` : ""}`;
  box.innerHTML = html;
}

function schedule() {
  if (timer) {
    clearInterval(timer);
    timer = null;
  }
  if (snapshot?.running) timer = setInterval(() => loadTools(), POLL_MS);
}

export async function loadTools({ quiet = false } = {}) {
  try {
    snapshot = await api("/api/tools");
    render();
    const running = Boolean(snapshot.running);
    if (wasRunning && !running) {
      const failed = (snapshot.tools || []).filter((item) => item.install?.state === "error");
      if (failed.length) toast(`${failed[0].label} 安装失败：${failed[0].install.error || ""}`, "error");
      else toast("外部工具已就绪", "success");
    }
    wasRunning = running;
    schedule();
    return snapshot;
  } catch (error) {
    if (!quiet) {
      const box = $("#toolsList");
      if (box) {
        box.innerHTML = `<p class="creds-result is-error">读取失败：${escapeHtml(
          reasonText(error, "接口不可用，请重启服务"),
        )}</p>`;
      }
    }
    return null;
  }
}

async function test(id, path) {
  setResult(id, "测试中…");
  try {
    const payload = await postJson("/api/tools/test", path ? { id, path } : { id });
    const result = payload?.result || {};
    if (result.ok) {
      setResult(
        id,
        `可用 · ${escapeHtml(result.version || "未知版本")} · ${escapeHtml(result.source || "")} · ${result.elapsed_ms} ms<br><code>${escapeHtml(
          result.path || "",
        )}</code>`,
        "is-ok",
      );
    } else {
      setResult(id, `不可用：${escapeHtml(result.message || "未知错误")}`, "is-error");
    }
  } catch (error) {
    setResult(id, escapeHtml(reasonText(error, "测试失败")), "is-error");
  }
}

async function save(id, path) {
  try {
    snapshot = await putJson("/api/tools", { paths: { [id]: path } });
    render();
    const status = tool(id)?.status || {};
    toast(
      path
        ? status.ok
          ? `已保存并生效：${status.version || "可用"}`
          : "已保存，但这个路径还不可用"
        : "已清除自定义路径",
      status.ok || !path ? "success" : "error",
    );
  } catch (error) {
    toast(reasonText(error, "保存失败"), "error");
  }
}

async function install(id) {
  try {
    snapshot = await postJson("/api/tools/install", { id });
    render();
    schedule();
  } catch (error) {
    toast(reasonText(error, "安装启动失败"), "error");
  }
}

async function cancel() {
  try {
    snapshot = await postJson("/api/tools/cancel", {});
    toast("已取消安装");
    render();
    schedule();
  } catch (error) {
    toast(reasonText(error, "取消失败"), "error");
  }
}

export function bindTools() {
  if (!$("#toolsList")) return;
  $("#toolsCancel")?.addEventListener("click", cancel);
}
