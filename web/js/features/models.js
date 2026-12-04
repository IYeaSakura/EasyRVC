/* Model selection, per-model parameter memory and the model import form. */

import { api } from "../core/api.js";
import { $, escapeHtml, on } from "../core/dom.js";
import { toast } from "../core/toast.js";
import { loadModelPrefs, saveModelPrefs, state } from "../core/state.js";
import { updateSliderLabels } from "./controls.js";

export function currentModelId() {
  return $("#modelSelect")?.value || "feiyu";
}

export function modelRecommended(modelId = currentModelId()) {
  const model = state.models.find((item) => item.id === modelId);
  const rec = model?.recommended || {};
  return {
    pitch: Number(rec.pitch ?? 0),
    indexRate: Number(rec.index_rate ?? 0.3),
    protect: Number(rec.protect ?? 0.33),
    rmsMix: Number(rec.rms_mix ?? 1.0),
  };
}

export function applyModelParams(modelId = currentModelId(), announce = false) {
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

export function rememberModelParams() {
  const modelId = currentModelId();
  state.modelPrefs[modelId] = {
    pitch: Number($("#pitch").value),
    indexRate: Number($("#indexRate").value),
    protect: Number($("#protect").value),
    rmsMix: Number($("#rmsMix").value),
  };
  saveModelPrefs();
  const hint = $("#presetHint");
  if (hint) {
    hint.textContent = "自定义参数（按模型记忆）";
    hint.classList.add("is-custom");
  }
}

export function forgetModelParams() {
  delete state.modelPrefs[currentModelId()];
  saveModelPrefs();
}

export function updateActiveModelInfo() {
  const select = $("#modelSelect");
  const active = state.models.find((m) => m.id === select.value) || state.models.find((m) => m.ready);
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

export function populateModelSelects() {
  const ready = state.models.filter((model) => model.ready);
  for (const selector of ["#ttsModel", "#rtModel"]) {
    const select = $(selector);
    if (!select) continue;
    const current = select.value;
    select.innerHTML = ready
      .map(
        (model) =>
          `<option value="${model.id}">${escapeHtml(model.name)} · ${escapeHtml(model.version)}</option>`,
      )
      .join("");
    if (ready.some((model) => model.id === current)) select.value = current;
    else if (ready.some((model) => model.id === "feiyu")) select.value = "feiyu";
  }
}

export function renderModelOptions(system) {
  const select = $("#modelSelect");
  select.innerHTML = "";
  for (const model of state.models) {
    const option = document.createElement("option");
    option.value = model.id;
    option.textContent = `${model.name} · ${model.version}`;
    if (!model.ready) {
      option.disabled = true;
      option.textContent += "（未下载）";
    }
    if (model.id === system.default_model) option.dataset.default = "1";
    select.appendChild(option);
  }
  const preferred =
    state.models.find((m) => m.id === system.default_model && m.ready) ||
    state.models.find((m) => m.ready);
  if (preferred) select.value = preferred.id;
  select.disabled = !preferred;
  if (preferred?.source && $("#modelSource")) $("#modelSource").href = preferred.source;
  return preferred;
}

/* ------------------------------------------------------------------ import */
async function importModel() {
  const pth = $("#importPth")?.files?.[0];
  const modelId = $("#importId")?.value.trim().toLowerCase() || "";
  if (!pth) {
    toast("请选择 .pth 权重", "error");
    return;
  }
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
    for (const field of ["#importPth", "#importIndex", "#importId", "#importName", "#importDesc", "#importLicense"]) {
      if ($(field)) $(field).value = "";
    }
    const { loadSystem } = await import("./system.js");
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

export function bindModelImport() {
  loadModelPrefs();
  on("#importModelBtn", "click", importModel);
}
