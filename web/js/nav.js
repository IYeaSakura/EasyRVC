/* Tab switching with hooks so features can react without navigation knowing them. */

import { $, $$ } from "./core/dom.js";

export const TABS = [
  "convert",
  "separate",
  "songs",
  "tts",
  "realtime",
  "research",
  "settings",
];

const hooks = new Map();

export function onTabEnter(name, handler) {
  if (!hooks.has(name)) hooks.set(name, []);
  hooks.get(name).push(handler);
}

export function currentTab() {
  return (location.hash || "#convert").replace("#", "") || "convert";
}

export function activateTab(name) {
  $$(".tab").forEach((tab) => tab.classList.toggle("is-active", tab.dataset.tab === name));
  $$(".tab-panel").forEach((panel) =>
    panel.classList.toggle("is-active", panel.id === `tab-${name}`),
  );
  for (const handler of hooks.get(name) || []) handler();
  if (history.replaceState) history.replaceState(null, "", `#${name}`);
  window.scrollTo({ top: 0, behavior: "smooth" });
}

export function bindTabs() {
  $$(".tab").forEach((tab) => tab.addEventListener("click", () => activateTab(tab.dataset.tab)));
  window.addEventListener("hashchange", () => {
    const name = currentTab();
    if (TABS.includes(name)) activateTab(name);
  });
  const initial = currentTab();
  if (TABS.includes(initial)) activateTab(initial);
  else if ($("#tab-convert")) activateTab("convert");
}
