/* Research console: sidebar recents, stats chart and the history table. */

import { api, postJson } from "../core/api.js";
import { $, escapeHtml, on } from "../core/dom.js";
import { fmt, statusLabel } from "../core/format.js";
import { detailRows } from "../core/logs.js";
import { state } from "../core/state.js";
import { toast } from "../core/toast.js";
import { setupCanvas } from "../core/waveform.js";

export async function loadRecentSidebar() {
  const box = $("#recentList");
  if (!box) return;
  try {
    const payload = await api("/api/history?limit=5");
    const jobs = (payload.jobs || []).filter((job) => job.status === "done");
    if (!jobs.length) {
      box.innerHTML = `<div class="empty-note">暂无记录</div>`;
      return;
    }
    box.innerHTML = jobs
      .map(
        (job) => `
        <div class="recent-item" data-job="${job.id}">
          <div><strong>${escapeHtml(job.input_name || "audio")}</strong><small>${escapeHtml(job.model_label || "Feiyu")} · ${fmt.time(job.created_at)}</small></div>
          <div style="text-align:right"><small>${fmt.rtf(job.metrics?.rtf)}</small><small>${String(job.device).toUpperCase()}</small></div>
        </div>`,
      )
      .join("");
    box.querySelectorAll(".recent-item").forEach((row) => {
      row.addEventListener("click", () => openRecent(row.dataset.job));
    });
  } catch {
    box.innerHTML = `<div class="empty-note">读取失败</div>`;
  }
}

async function openRecent(jobId) {
  const { openConvertJob } = await import("./convert.js");
  await openConvertJob(jobId);
}

export async function loadResearch() {
  await Promise.all([refreshStats(), loadHistory()]);
}

export async function refreshStats() {
  try {
    const stats = await api("/api/stats");
    $("#statTotal").textContent = stats.total ?? 0;
    $("#statDone").textContent = `${stats.done ?? 0} 成功 · ${stats.failed ?? 0} 失败`;
    $("#statGpuRtf").textContent =
      stats.gpu?.avg_rtf !== null && stats.gpu?.avg_rtf !== undefined
        ? stats.gpu.avg_rtf.toFixed(3)
        : "—";
    $("#statGpuCount").textContent = stats.gpu?.count
      ? `${stats.gpu.count} 次 · 最快 ${stats.gpu.best_rtf}`
      : "暂无记录";
    $("#statCpuRtf").textContent =
      stats.cpu?.avg_rtf !== null && stats.cpu?.avg_rtf !== undefined
        ? stats.cpu.avg_rtf.toFixed(3)
        : "—";
    $("#statCpuCount").textContent = stats.cpu?.count
      ? `${stats.cpu.count} 次 · 最快 ${stats.cpu.best_rtf}`
      : "暂无记录";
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
  const styles = getComputedStyle(document.documentElement);
  const colorFaint = styles.getPropertyValue("--faint").trim() || "#8a887c";
  const colorGpu = styles.getPropertyValue("--accent").trim() || "#b84c2f";
  const colorCpu = styles.getPropertyValue("--secondary").trim() || "#2f6b5f";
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
    const barH = Math.max(2, (job.metrics.rtf / max) * chartH);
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

function renderHistory(jobs) {
  const body = $("#historyBody");
  if (!jobs.length) {
    body.innerHTML = `<tr><td colspan="11" class="empty-cell">还没有转换记录</td></tr>`;
    return;
  }
  body.innerHTML = jobs
    .map((job) => {
      const metrics = job.metrics || {};
      return `<tr data-job="${job.id}">
        <td class="check-cell"><input type="checkbox" data-pick="${job.id}" aria-label="选择这条记录" /></td>
        <td>${fmt.time(job.created_at)}</td>
        <td><span class="device-chip ${job.device}">${String(job.device).toUpperCase()}</span></td>
        <td>${escapeHtml(job.model_label || "Feiyu")}</td>
        <td>${fmt.sec(job.input_duration, 1)}</td>
        <td>${fmt.sec(job.elapsed || metrics.elapsed_mean_s)}</td>
        <td class="mono">${fmt.rtf(metrics.rtf)}</td>
        <td class="mono">${fmt.sec(metrics.f0_seconds, 2)}</td>
        <td class="mono">${fmt.mb(metrics.peak_vram_mb)}</td>
        <td><span class="status-chip ${job.status}">${statusLabel(job.status)}</span></td>
        <td class="row-actions"><button class="row-action" data-detail="${job.id}">详情 →</button><button class="row-action is-danger" data-drop="${job.id}">删除</button></td>
      </tr>`;
    })
    .join("");
  body.querySelectorAll("tr").forEach((row) => {
    row.addEventListener("click", (event) => {
      if (event.target.closest("[data-pick], [data-drop], [data-detail]")) return;
      openJobDialog(row.dataset.job);
    });
  });
  for (const box of body.querySelectorAll("[data-pick]")) {
    box.addEventListener("change", syncHistoryActions);
  }
  for (const button of body.querySelectorAll("[data-drop]")) {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      deleteOne(button.dataset.drop);
    });
  }
  syncHistoryActions();
}

async function openJobDialog(jobId) {
  try {
    const job = await api(`/api/jobs/${jobId}`);
    $("#dialogTitle").textContent = `${job.model_label || "Feiyu"} · ${job.device?.toUpperCase()}`;
    const metrics = job.metrics || {};
    const details = [
      ["任务 ID", job.id],
      ["状态", statusLabel(job.status)],
      ["设备", `${job.device} / F0 ${job.f0_device}`],
      ["创建时间", fmt.time(job.created_at)],
      ["音频时长", fmt.sec(job.input_duration)],
      ["总耗时", fmt.sec(job.elapsed)],
      ["RTF", fmt.rtf(metrics.rtf)],
      ["Speed", metrics.speed_x ? `${metrics.speed_x}×` : "—"],
      ["F0 耗时", fmt.sec(metrics.f0_seconds, 3)],
      ["推理耗时", fmt.sec(metrics.inference_seconds, 3)],
      ["峰值显存", fmt.mb(metrics.peak_vram_mb)],
      ["模型加载", fmt.sec(metrics.model_load_s, 2)],
    ];
    const inputUrl = job.input_url || `/api/jobs/${job.id}/input`;
    const outputUrl = job.audio_url || `/api/jobs/${job.id}/audio`;
    const mp3Url = job.mp3_url || `/api/jobs/${job.id}/audio?format=mp3`;
    const preview = `
        <h4>试听</h4>
        <div class="preview-grid">
          <div class="preview-card">
            <div class="preview-head"><strong>原始音频</strong><span>${fmt.sec(job.input_duration, 1)}</span></div>
            <audio controls preload="metadata" src="${inputUrl}"></audio>
          </div>
          <div class="preview-card">
            <div class="preview-head"><strong>转换结果</strong><span>${
              job.status === "done" ? fmt.sec(job.input_duration, 1) : statusLabel(job.status)
            }</span></div>
            ${
              job.status === "done"
                ? `<audio controls preload="metadata" src="${outputUrl}"></audio>
                   <div class="preview-actions">
                     <a class="download-btn primary-download" href="${outputUrl}?download=1" download>下载 WAV</a>
                     <a class="download-btn" href="${mp3Url}" download>MP3</a>
                   </div>`
                : `<p class="muted">这次没有可试听的结果。</p>`
            }
          </div>
        </div>`;
    const html = `
        ${preview}
        <h4>概览</h4>
        <div class="detail-grid">${details.map(([key, value]) => `<div class="detail-item"><span>${escapeHtml(key)}</span><strong>${escapeHtml(value ?? "—")}</strong></div>`).join("")}</div>
        <h4>参数</h4>
        <pre>${escapeHtml(JSON.stringify(job.params || {}, null, 2))}</pre>
        <h4>运行日志</h4>
        <div class="job-log">${detailRows(job.logs)}</div>
        <h4>指标</h4>
        <pre>${escapeHtml(JSON.stringify(metrics, null, 2))}</pre>
      `;
    $("#dialogBody").innerHTML = html;
    $("#jobDialog").showModal();
  } catch (error) {
    toast(error.message, "error");
  }
}

function selectedIds() {
  return [...document.querySelectorAll("#historyBody [data-pick]:checked")].map(
    (box) => box.dataset.pick,
  );
}

function syncHistoryActions() {
  const ids = selectedIds();
  const button = $("#historyDelete");
  if (button) {
    button.disabled = !ids.length;
    button.textContent = ids.length ? `删除选中（${ids.length}）` : "删除选中";
  }
  const all = $("#historySelectAll");
  const boxes = [...document.querySelectorAll("#historyBody [data-pick]")];
  if (all) {
    all.checked = boxes.length > 0 && ids.length === boxes.length;
    all.indeterminate = ids.length > 0 && ids.length < boxes.length;
  }
}

async function deleteSelected() {
  const ids = selectedIds();
  if (!ids.length) return;
  if (!window.confirm(`删除选中的 ${ids.length} 条记录及其音频文件？删除后不可恢复。`)) return;
  try {
    const payload = await postJson("/api/history/delete", { ids });
    const skipped = payload.skipped?.length || 0;
    toast(
      `已删除 ${payload.removed} 条，释放 ${(payload.freed_bytes / 1048576).toFixed(1)} MB${
        skipped ? `，${skipped} 条进行中已跳过` : ""
      }`,
      "success",
    );
    await loadResearch();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function deleteOne(id) {
  if (!window.confirm("删除这条记录及其音频文件？删除后不可恢复。")) return;
  try {
    await api(`/api/history/${id}`, { method: "DELETE" });
    toast("已删除", "success");
    await loadResearch();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function cleanupNow() {
  try {
    const payload = await postJson("/api/history/cleanup", {});
    toast(
      payload.removed
        ? `清理了 ${payload.removed} 条，释放 ${(payload.freed_bytes / 1048576).toFixed(1)} MB`
        : "没有超出保留策略的记录",
      "success",
    );
    await loadResearch();
    return payload;
  } catch (error) {
    toast(error.message, "error");
    return null;
  }
}

export { cleanupNow };

export function bindResearch() {
  on("#refreshHistory", "click", loadResearch);
  on("#historyDelete", "click", deleteSelected);
  on("#historyCleanup", "click", cleanupNow);
  on("#historySelectAll", "change", (event) => {
    for (const box of document.querySelectorAll("#historyBody [data-pick]")) {
      box.checked = event.target.checked;
    }
    syncHistoryActions();
  });
  on("#filterDevice", "change", loadHistory);
  on("#filterStatus", "change", loadHistory);
  const dialog = $("#jobDialog");
  on("#closeDialog", "click", () => dialog?.close());
  dialog?.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}
