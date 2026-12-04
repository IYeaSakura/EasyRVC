/* Single mutable app state plus localStorage-backed preferences. */

const PREFS_KEY = "easyrvc.prefs";
const MODEL_KEY = "easyrvc.modelParams";

export const DEFAULTS = {
  pitch: 0,
  indexRate: 0.3,
  protect: 0.33,
  rmsMix: 1.0,
  f0Method: "rmvpe",
};

export const state = {
  system: null,
  models: [],
  file: null,
  inputUrl: null,
  job: null,
  pollTimer: null,
  tickTimer: null,
  startedAt: 0,
  lastStage: "",
  logs: [],
  inputPeaks: null,
  outputPeaks: null,
  history: [],
  audioCtx: null,
  busy: false,
  keepAccompaniment: true,
  modelPrefs: {},
  ttsJob: null,
  ttsBusy: false,
  ttsTimer: null,
  realtimeTimer: null,
  realtimeRunning: false,
  realtimeRecommended: null,
  convertRecommended: null,
  auth: { enabled: false, authenticated: true, kind: "local" },
  nodeMode: false,
  relay: null,
  sepFile: null,
  sepUrl: null,
  sepBusy: false,
  sepJob: null,
  songs: { enabled: false, sources: [], results: [], job: null, query: "" },
};

function readJSON(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) || fallback : fallback;
  } catch {
    return fallback;
  }
}

function writeJSON(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* storage may be disabled */
  }
}

export function loadModelPrefs() {
  state.modelPrefs = readJSON(MODEL_KEY, {});
  return state.modelPrefs;
}

export function saveModelPrefs() {
  writeJSON(MODEL_KEY, state.modelPrefs);
}

export function loadPrefs() {
  return readJSON(PREFS_KEY, {});
}

export function savePrefs(prefs) {
  writeJSON(PREFS_KEY, prefs);
}
