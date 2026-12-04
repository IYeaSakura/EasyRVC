/* Relay agent configuration plus the "compute node" lock screen. */

import { api, postJson, putJson } from "../core/api.js";
import { $, $$, escapeHtml, on } from "../core/dom.js";
import { logText, normalizeLogs } from "../core/logs.js";
import { state } from "../core/state.js";
import { toast } from "../core/toast.js";
import { loadSystem } from "./system.js";

let relayPoll = null;

export async function loadRelay(force = false) {
  try {
    const data = await api("/api/relay/status");
    state.relay = data;
    renderRelay(data, force);
    return data;
  } catch (error) {
    const message = $("#relayMessage");
    if (message) {
      message.textContent = error.message;
      message.className = "relay-message is-bad";
    }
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
    $("#relayLocalKey").placeholder = data.local_key_set
      ? "已设置，留空保持不变"
      : "本地也开公网模式时填写";
    $("#relayEnabled").checked = Boolean(data.enabled);
    const nodeToggle = $("#relayNodeMode");
    if (nodeToggle) nodeToggle.checked = Boolean(data.node_mode);
  }
  $("#relayState").textContent = data.running ? "RUNNING" : data.enabled ? "READY / STOPPED" : "未配置";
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

export async function saveRelay(silent = false) {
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
  const data = await putJson("/api/relay/config", payload);
  state.relay = data.relay;
  renderRelay(data.relay, true);
  if (data.relay.node_mode) setNodeMode(true);
  if (!silent) toast("中转配置已保存", "success");
  return data.relay;
}

async function testRelay() {
  try {
    await saveRelay(true);
    const result = await postJson("/api/relay/test");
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

/* --------------------------------------------------------------- node mode */
export function setNodeMode(enabled) {
  state.nodeMode = Boolean(enabled);
  document.body.classList.toggle("node-mode", state.nodeMode);
  const screen = $("#nodeScreen");
  if (screen) screen.hidden = !state.nodeMode;
  if (state.nodeMode && state.relay) renderNode(state.relay);
}

function renderNode(data) {
  if (!data) return;
  const agent = data.agent || {};
  const current = agent.current_job;
  const agentState = agent.state || (data.running ? "starting" : "stopped");
  const stale = Boolean(agent.stale);
  let label = "未配置";
  let cls = "";
  if (data.url) {
    if (stale) {
      label = "心跳超时";
      cls = "is-bad";
    } else if (agentState === "error") {
      label = "异常";
      cls = "is-bad";
    } else if (agentState === "working" || agentState === "uploading") {
      label = "任务中";
      cls = "is-work";
    } else if (data.running) {
      label = "在线";
      cls = "is-good";
    } else {
      label = "已停止";
      cls = "is-bad";
    }
  }
  $("#nodeState").textContent = label;
  $("#nodeState").className = `node-state ${cls}`;
  $("#nodeRelayUrl").textContent = data.url || "未配置 Relay";
  $("#nodeLocalUrl").textContent = data.local_url || "—";
  $("#nodeAgentId").textContent = data.agent_id || "—";
  $("#nodePid").textContent = data.pid || "—";
  $("#nodeQueue").textContent = String(agent.queue_depth ?? 0);
  $("#nodeModels").textContent = String(agent.models_count ?? 0);
  $("#nodeWorkerState").textContent = agentState;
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
    $("#nodeTaskMeta").textContent =
      [current.model_id, current.device, current.input_name].filter(Boolean).join(" · ") || "—";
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
    $("#nodeTaskLogs").textContent = logText(current.logs || []);
  }

  const recent = agent.recent_tasks || [];
  $("#nodeRecent").innerHTML = recent.length
    ? recent
        .slice()
        .reverse()
        .map(
          (task) =>
            `<button type="button" class="node-recent-item" data-node-job="${escapeHtml(task.local_job_id || "")}" data-node-audio="${escapeHtml(task.audio_url || "")}" data-node-title="${escapeHtml(`${task.kind || "task"} · ${task.id || ""}`)}"><div><strong>${escapeHtml(task.kind || "task")}</strong> <small>${escapeHtml(task.id || "")}</small><br><small>${escapeHtml(task.stage || "")}${task.error ? ` · ${escapeHtml(task.error)}` : ""}</small></div><small class="${task.status === "done" ? "ok" : "bad"}">${task.status === "done" ? "完成" : "失败"}</small></button>`,
        )
        .join("")
    : `<div class="node-empty">暂无任务</div>`;
  $$("#nodeRecent [data-node-job]").forEach((button) => {
    button.addEventListener("click", () =>
      openNodeTask(button.dataset.nodeJob, button.dataset.nodeAudio, button.dataset.nodeTitle),
    );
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
      ? logText(entries, entries.length)
      : "暂无任务日志";
  } catch (error) {
    $("#nodeDialogLogs").textContent = error.message;
  }
}

async function exitNodeMode() {
  if (!confirm("退出算力节点模式并恢复本地操作？")) return;
  try {
    await postJson("/api/relay/mode", { enabled: false });
    state.nodeMode = false;
    setNodeMode(false);
    await loadSystem();
    await loadRelay(true);
    toast("已退出算力节点模式");
  } catch (error) {
    toast(error.message, "error");
  }
}

export function bindRelay() {
  on("#relayUseCurrent", "click", () => {
    $("#relayLocalUrl").value = location.origin;
    toast(`本地地址设为 ${location.origin}`);
  });
  on("#relaySave", "click", async () => {
    try {
      await saveRelay();
    } catch (error) {
      toast(error.message, "error");
    }
  });
  on("#relayTest", "click", testRelay);
  on("#relayStart", "click", async () => {
    try {
      $("#relayEnabled").checked = true;
      await saveRelay(true);
      const data = await postJson("/api/relay/start");
      renderRelay(data.relay, true);
      toast("Agent 已启动", "success");
    } catch (error) {
      toast(error.message, "error");
    }
  });
  on("#relayStop", "click", async () => {
    try {
      const data = await postJson("/api/relay/stop");
      $("#relayEnabled").checked = false;
      renderRelay(data.relay, true);
      toast("Agent 已停止");
    } catch (error) {
      toast(error.message, "error");
    }
  });
  if (relayPoll) clearInterval(relayPoll);
  relayPoll = setInterval(() => loadRelay(false), 5000);
}

export function bindNodeMode() {
  on("#nodeExit", "click", exitNodeMode);
  const dialog = $("#nodeTaskDialog");
  on("#nodeDialogClose", "click", () => dialog?.close());
  dialog?.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}
