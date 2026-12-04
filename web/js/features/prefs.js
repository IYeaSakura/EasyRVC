/* Remembering and restoring the conversion form between visits. */

import { $ } from "../core/dom.js";
import { loadPrefs, savePrefs, state } from "../core/state.js";
import {
  currentDevice,
  currentF0,
  setDevice,
  setF0,
  setMode,
  updateF0Buttons,
  updateSegmentHint,
} from "./controls.js";
import { applyModelParams, currentModelId } from "./models.js";

export function savePreferences() {
  savePrefs({
    device: currentDevice(),
    f0: currentF0(),
    runs: $("#runs").value,
    f0Method: $("#f0Method").value,
    model: $("#modelSelect").value,
    mode: state.keepAccompaniment ? "song" : "vocal",
    segmentSeconds: $("#segmentSeconds").value,
    segmentAction: $("#segmentAction").value,
  });
}

export function restorePreferences() {
  const prefs = loadPrefs();
  if (prefs.device === "gpu" && !state.system?.runtime?.gpu?.available) prefs.device = "cpu";
  setDevice(prefs.device === "cpu" ? "cpu" : "gpu");
  if (prefs.f0 === "gpu" && currentDevice() === "gpu") setF0("gpu");
  else setF0("cpu");
  if (prefs.runs !== undefined) $("#runs").value = prefs.runs;
  if (prefs.f0Method && !$(`#f0Method option[value="${prefs.f0Method}"]`)?.disabled) {
    $("#f0Method").value = prefs.f0Method;
  }
  if (prefs.model && state.models.some((m) => m.id === prefs.model && m.ready)) {
    $("#modelSelect").value = prefs.model;
  }
  if (prefs.segmentSeconds !== undefined) $("#segmentSeconds").value = prefs.segmentSeconds;
  if (prefs.segmentAction !== undefined) $("#segmentAction").value = prefs.segmentAction;
  updateSegmentHint();
  setMode(prefs.mode === "vocal" ? "vocal" : "song");
  applyModelParams(currentModelId());
  updateF0Buttons();
}
