/* Login, logout and API-key management. */

import { api, onUnauthorized, postJson } from "../core/api.js";
import { $, escapeHtml, on } from "../core/dom.js";
import { state } from "../core/state.js";
import { toast } from "../core/toast.js";
import { loadRelay, setNodeMode } from "./relay.js";
import { loadRecentSidebar } from "./research.js";
import { loadSystem } from "./system.js";

export async function loadAuth() {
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

export function showLogin() {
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
  } catch {
    /* ignore */
  }
  loadRecentSidebar();
}

async function loadKeys() {
  const box = $("#keyList");
  if (!box || !state.auth.enabled) return;
  try {
    const payload = await api("/api/auth/keys");
    const keys = payload.keys || [];
    box.innerHTML = keys.length
      ? keys
          .map(
            (key) =>
              `<div class="key-item"><div><strong>${escapeHtml(key.name)}</strong><br><small>${escapeHtml(key.prefix)}… · ${escapeHtml((key.scopes || []).join(", "))}${key.revoked_at ? " · 已吊销" : ""}</small></div>${key.revoked_at ? "" : `<button class="row-action" data-revoke="${key.id}">吊销</button>`}</div>`,
          )
          .join("")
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
    const payload = await postJson("/api/auth/keys", {
      name: name || "我的脚本",
      scopes: ["read", "convert"],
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

export function bindAuth() {
  onUnauthorized(showLogin);
  on("#authButton", "click", () => {
    if (state.auth.authenticated) logout();
    else showLogin();
  });
  on("#loginForm", "submit", submitLogin);
  on("#logoutButton", "click", logout);
  on("#createKey", "click", () => {
    const name = prompt("密钥名称", "我的脚本");
    if (name !== null) createKey(name);
  });
  on("#createKeyInline", "click", () => createKey($("#keyName")?.value));
  on("#copyKey", "click", async () => {
    try {
      await navigator.clipboard.writeText($("#newKeyValue").textContent || "");
      toast("已复制密钥", "success");
    } catch {
      toast("复制失败，请手动选择", "error");
    }
  });
}
