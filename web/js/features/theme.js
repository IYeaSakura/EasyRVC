/* Light / dark theme toggle. */

import { $ } from "../core/dom.js";

const ICONS = {
  sun: '<svg class="sun" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="4" stroke="currentColor" stroke-width="1.6"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
  moon: '<svg class="moon" viewBox="0 0 24 24" fill="none"><path d="M20 15.2A8.2 8.2 0 0 1 8.8 4a8.5 8.5 0 1 0 11.2 11.2Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>',
};

export function applyTheme(theme, persist = true) {
  const next = theme === "dark" ? "dark" : "light";
  document.documentElement.dataset.theme = next;
  document.documentElement.style.colorScheme = next;
  for (const button of [$("#themeToggle"), $("#nodeThemeToggle")]) {
    if (!button) continue;
    button.innerHTML = ICONS[next === "dark" ? "sun" : "moon"];
    button.title = next === "dark" ? "切换到浅色主题" : "切换到深色主题";
    button.setAttribute("aria-label", button.title);
  }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", next === "dark" ? "#141613" : "#f4f0e7");
  if (persist) {
    try {
      localStorage.setItem("easyrvc.theme", next);
    } catch {
      /* ignore */
    }
  }
}

export function bindTheme() {
  applyTheme(document.documentElement.dataset.theme || "light", false);
  const toggle = () =>
    applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
  $("#themeToggle")?.addEventListener("click", toggle);
  $("#nodeThemeToggle")?.addEventListener("click", toggle);
}
