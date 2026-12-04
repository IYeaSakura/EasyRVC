/* Entry point: bind every feature, then decide what to show first. */

import { state } from "./core/state.js";
import { bindTabs, onTabEnter } from "./nav.js";
import { bindAssets, loadAssets } from "./features/assets.js";
import { bindTools, loadTools } from "./features/tools.js";
import { bindAuth, loadAuth, showLogin } from "./features/auth.js";
import {
  bindConvertControls,
  bindConvertKeys,
  bindFileInput,
  initConvertTab,
} from "./features/convert.js";
import { bindLevel } from "./features/level.js";
import { bindModelImport } from "./features/models.js";
import { bindNodeMode, bindRelay, loadRelay } from "./features/relay.js";
import {
  bindRealtime,
  loadRealtimeDevices,
  loadRealtimeRecommended,
} from "./features/realtime.js";
import { bindResearch, loadRecentSidebar, loadResearch, refreshStats } from "./features/research.js";
import { bindSeparation, loadSeparationBackends } from "./features/separate.js";
import { bindSettings, loadRetention, refreshSettings } from "./features/settings.js";
import { bindCredentials, loadCredentials } from "./features/credentials.js";
import { bindSongs, loadSongHistory, loadSongSources } from "./features/songs.js";
import { bindSystem, loadDebugLogs, loadSystem } from "./features/system.js";
import { bindTheme } from "./features/theme.js";
import { bindTts, loadTtsVoices } from "./features/tts.js";

function registerTabHooks() {
  onTabEnter("research", loadResearch);
  onTabEnter("settings", async () => {
    loadRelay(true);
    loadDebugLogs();
    await Promise.all([
      loadSongSources(),
      loadCredentials(),
      loadAssets({ quiet: true }),
      loadTools({ quiet: true }),
      loadRetention(),
    ]);
    refreshSettings();
  });
  onTabEnter("tts", loadTtsVoices);
  onTabEnter("separate", loadSeparationBackends);
  onTabEnter("realtime", loadRealtimeDevices);
  onTabEnter("realtime", loadRealtimeRecommended);
  onTabEnter("songs", () => {
    loadSongSources();
    loadSongHistory();
  });
}

async function init() {
  registerTabHooks();
  bindTabs();
  bindTheme();
  bindLevel();
  bindAuth();
  bindModelImport();
  bindRelay();
  bindNodeMode();
  bindSystem();
  bindConvertControls();
  bindSeparation();
  bindFileInput();
  bindConvertKeys();
  bindResearch();
  bindTts();
  bindRealtime();
  bindSongs();
  bindCredentials();
  bindAssets();
  bindTools();
  bindSettings();
  initConvertTab();

  await loadAuth();
  if (state.auth.enabled && !state.auth.authenticated) {
    showLogin();
    return;
  }
  const relay = await loadRelay(true);
  if (relay?.node_mode) return; // the node lock screen now owns the view

  await loadSystem();
  await refreshStats();
  loadRecentSidebar();
  refreshSettings();

  setInterval(() => {
    if (document.querySelector("#tab-research.is-active")) refreshStats();
  }, 30000);
}

document.addEventListener("DOMContentLoaded", init);
