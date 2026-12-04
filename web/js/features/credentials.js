/* 音源登录凭据：设置页里的一张普通表单。

   保存 = 写 data/song_credentials.json（WebUI 的值优先于环境变量）；
   测试 = 让平台自己回答「这个 Cookie 还能用吗」，测完不落盘。

   两个动作都不需要重启：真正取歌的代码每次都走 credentials.value()。 */

import { api, postJson, putJson, reasonText } from "../core/api.js";
import { $, $$, escapeHtml } from "../core/dom.js";
import { toast } from "../core/toast.js";

/* ok 类会显示成绿色，其余按级别上色 */
const LEVEL_CLASS = {
  vip: "is-ok",
  login: "is-ok",
  ok: "is-ok",
  anonymous: "is-warn",
  error: "is-error",
};

/* 代理地址不是机密，没必要遮起来 */
const PLAIN = new Set(["proxy"]);

let fields = [];
let testing = false;

/* ------------------------------------------------------------------ 渲染 */
function chip(field) {
  if (!field.configured) return `<span class="creds-chip">未配置</span>`;
  if (field.source === "env") {
    return `<span class="creds-chip is-env" title="来自环境变量 ${escapeHtml(field.env || "")}">来自环境变量</span>`;
  }
  return `<span class="creds-chip is-on">已保存</span>`;
}

function row(field) {
  const secret = !PLAIN.has(field.id);
  const placeholder = field.configured ? field.preview : field.placeholder;
  const clear =
    field.source === "saved"
      ? `<button class="creds-clear" type="button" data-cred-clear="${field.id}">清除这一项</button>`
      : "";
  return `<div class="creds-row" data-cred-row="${field.id}">
    <label class="creds-label" for="cred-${field.id}">${escapeHtml(field.label)}</label>
    <div class="creds-control">
      <input class="text-input" id="cred-${field.id}" data-cred="${field.id}" type="${
        secret ? "password" : "text"
      }" autocomplete="off" spellcheck="false" placeholder="${escapeHtml(placeholder)}" />
      ${
        secret
          ? `<button class="creds-eye" type="button" data-cred-eye="${field.id}" aria-label="显示或隐藏">显示</button>`
          : ""
      }
    </div>
    <button class="ghost-btn creds-test" type="button" data-cred-test="${field.id}">测试</button>
    <div class="creds-meta">${chip(field)}${clear}${
      field.env ? `<code class="creds-env">${escapeHtml(field.env)}</code>` : ""
    }</div>
    <p class="creds-hint">${escapeHtml(field.hint)}</p>
    <p class="creds-result" data-cred-result="${field.id}" hidden></p>
  </div>`;
}

function syncNote() {
  const note = $("#credsSavedNote");
  if (!note) return;
  const ready = fields.filter((field) => field.configured).length;
  note.textContent = fields.length
    ? `${ready} / ${fields.length} 项已配置 · 只在本机`
    : "只保存在本机";
}

function render() {
  const box = $("#songCredsRows");
  syncNote();
  if (!box) return;
  if (!fields.length) {
    box.innerHTML = `<p class="muted">没有可配置的音源。</p>`;
    return;
  }
  box.innerHTML = fields.map((field) => row(field)).join("");
  for (const button of $$("[data-cred-test]")) {
    button.addEventListener("click", () => testField(button.dataset.credTest));
  }
  for (const button of $$("[data-cred-eye]")) {
    button.addEventListener("click", () => toggleEye(button.dataset.credEye));
  }
  for (const button of $$("[data-cred-clear]")) {
    button.addEventListener("click", () => clearField(button.dataset.credClear));
  }
}

export async function loadCredentials() {
  const box = $("#songCredsRows");
  try {
    const payload = await api("/api/songs/credentials");
    fields = payload.fields || [];
    render();
    return fields;
  } catch (error) {
    if (box) {
      box.innerHTML = `<p class="creds-result is-error">读取失败：${escapeHtml(
        reasonText(error, "接口不可用，请确认服务已重启到最新版本"),
      )}</p>`;
    }
    return null;
  }
}

/* ------------------------------------------------------------------ 交互 */
function toggleEye(id) {
  const input = $(`#cred-${id}`);
  const button = $(`[data-cred-eye="${id}"]`);
  if (!input || !button) return;
  const hidden = input.type === "password";
  input.type = hidden ? "text" : "password";
  button.textContent = hidden ? "隐藏" : "显示";
  button.classList.toggle("is-on", hidden);
  if (hidden) input.focus({ preventScroll: true });
}

function showResult(id, state, text) {
  const box = $(`[data-cred-result="${id}"]`);
  if (!box) return;
  box.hidden = !text;
  box.className = `creds-result ${state}`;
  box.textContent = text;
}

function setTesting(id, on) {
  const rowBox = $(`[data-cred-row="${id}"]`);
  const button = $(`[data-cred-test="${id}"]`);
  if (rowBox) rowBox.classList.toggle("is-testing", on);
  if (button) {
    button.disabled = on;
    button.textContent = on ? "测试中…" : "测试";
  }
}

/** 测试单个平台；`value` 有值时测输入框，否则测当前生效的值。 */
async function testField(id) {
  const input = $(`#cred-${id}`);
  const typed = (input?.value || "").trim();
  const body = { id };
  if (typed) body.value = typed;
  setTesting(id, true);
  showResult(id, "is-busy", typed ? "正在用输入框里的值测试…" : "正在测试当前生效的值…");
  try {
    const payload = await postJson("/api/songs/credentials/test", body);
    const result = payload.result || {};
    const state = LEVEL_CLASS[result.level] || "is-error";
    const parts = [result.message || "没有返回结果"];
    if (result.elapsed_ms) parts.push(`${result.elapsed_ms} ms`);
    if (result.pending) parts.push("仅测试，未保存");
    showResult(id, state, parts.join(" · "));
    return Boolean(result.ok);
  } catch (error) {
    showResult(id, "is-error", reasonText(error, "测试失败：接口不可用，请重启服务"));
    return false;
  } finally {
    setTesting(id, false);
  }
}

async function testAll() {
  if (testing) return;
  testing = true;
  const button = $("#songCredsTestAll");
  if (button) {
    button.disabled = true;
    button.textContent = "逐个测试中…";
  }
  let passed = 0;
  try {
    for (const field of fields) {
      if (await testField(field.id)) passed += 1;
    }
  } finally {
    testing = false;
    if (button) {
      button.disabled = false;
      button.textContent = "测试全部";
    }
    const message =
      passed === 0 ? "没有一项通过：先填 Cookie 或代理再测试" : `${passed} / ${fields.length} 项通过`;
    const status = $("#songCredsStatus");
    if (status) status.textContent = message;
    toast(message, passed > 0 && passed === fields.length ? "success" : "error");
  }
}

function collect() {
  const values = {};
  for (const input of $$("[data-cred]")) {
    const value = input.value.trim();
    if (value) values[input.dataset.cred] = value;
  }
  return values;
}

async function save() {
  const values = collect();
  const status = $("#songCredsStatus");
  if (!Object.keys(values).length) {
    toast("输入框都是空的，没有要保存的内容", "error");
    if (status) status.textContent = "留空的项表示保持原值";
    return;
  }
  const button = $("#songCredsSave");
  if (button) button.disabled = true;
  if (status) status.textContent = "保存中…";
  try {
    const payload = await putJson("/api/songs/credentials", values);
    fields = payload.fields || fields;
    render();
    if (status) status.textContent = `已保存 ${Object.keys(values).length} 项`;
    toast("凭据已保存", "success");
    document.dispatchEvent(new CustomEvent("easyrvc:credentials"));
  } catch (error) {
    const message = reasonText(error, "保存失败，请确认服务已更新");
    if (status) status.textContent = message;
    toast(message, "error");
  } finally {
    if (button) button.disabled = false;
  }
}

async function clearField(id) {
  try {
    const payload = await putJson("/api/songs/credentials", { [id]: "" });
    fields = payload.fields || fields;
    render();
    const status = $("#songCredsStatus");
    if (status) status.textContent = "已清除该项，回退到环境变量";
    toast("已清除", "success");
    document.dispatchEvent(new CustomEvent("easyrvc:credentials"));
  } catch (error) {
    toast(reasonText(error, "清除失败"), "error");
  }
}

async function resetAll() {
  if (!window.confirm("清空所有已保存的音源凭据？环境变量里的配置不受影响。")) return;
  try {
    const payload = await api("/api/songs/credentials", { method: "DELETE" });
    fields = payload.fields || [];
    render();
    const status = $("#songCredsStatus");
    if (status) status.textContent = "已全部清空";
    toast("已清空", "success");
    document.dispatchEvent(new CustomEvent("easyrvc:credentials"));
  } catch (error) {
    toast(reasonText(error, "清空失败"), "error");
  }
}

/* ------------------------------------------------------------------ 绑定 */
export function bindCredentials() {
  const form = $("#songCredsForm");
  if (!form) return;
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    save();
  });
  $("#songCredsTestAll")?.addEventListener("click", testAll);
  $("#songCredsReset")?.addEventListener("click", resetAll);
}
