/* Interface level: 新手 sees only the handful of controls that matter,
   专业 unlocks everything else.

   The switch itself is pure CSS (`html[data-level]`), so a control only has to
   carry `.expert-only` (hidden in 新手) or `.novice-only` (hidden in 专业) to
   follow the level — no JS bookkeeping per widget. */

import { $, $$ } from "../core/dom.js";
import { toast } from "../core/toast.js";

const KEY = "easyrvc.uiLevel";
const LEVELS = ["basic", "expert"];

const SWITCHES = "#levelSwitch button, [data-level-switch] button, .level-card[data-level]";

export function currentLevel() {
  const value = document.documentElement.dataset.level;
  return LEVELS.includes(value) ? value : "basic";
}

function syncSwitches() {
  const level = currentLevel();
  for (const button of $$(SWITCHES)) {
    const active = button.dataset.level === level;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-pressed", String(active));
  }
  const label = $("#levelState");
  if (label) label.textContent = level === "expert" ? "专业" : "新手";
}

export function setLevel(level, { persist = true, silent = false } = {}) {
  const next = LEVELS.includes(level) ? level : "basic";
  document.documentElement.dataset.level = next;
  const advanced = $("details.advanced");
  if (advanced) advanced.open = next === "expert";
  syncSwitches();
  if (persist) {
    try {
      localStorage.setItem(KEY, next);
    } catch {
      /* storage may be disabled */
    }
  }
  if (!silent) {
    toast(
      next === "expert" ? "已切到专业模式：全部参数可见" : "已切到新手模式：只留常用参数",
      "success",
    );
  }
  document.dispatchEvent(new CustomEvent("easyrvc:level", { detail: { level: next } }));
  return next;
}

export function bindLevel() {
  for (const button of $$(SWITCHES)) {
    button.addEventListener("click", () => setLevel(button.dataset.level));
  }
  $("#hintToExpert")?.addEventListener("click", () => {
    setLevel("expert");
    $("details.advanced")?.scrollIntoView({ block: "center", behavior: "smooth" });
  });
  // 刷新时把 <details> 的展开状态对齐到当前档位
  const advanced = $("details.advanced");
  if (advanced) advanced.open = currentLevel() === "expert";
  syncSwitches();
}
