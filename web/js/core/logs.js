/* Job log helpers shared by the conversion, node and research views. */

import { escapeHtml } from "./dom.js";
import { fmt } from "./format.js";

export function normalizeLogs(logs) {
  if (!Array.isArray(logs)) return [];
  return logs.map((entry) => (typeof entry === "string" ? { message: entry, stage: "log" } : entry));
}

export function logText(entries, limit = 12) {
  const normalized = normalizeLogs(entries).slice(-limit);
  return normalized.length
    ? normalized
        .map((entry) => `${fmt.stamp(entry.t)}  ${entry.stage || ""}  ${entry.message || ""}`)
        .join("\n")
    : "等待任务日志…";
}

export function logRows(entries) {
  return normalizeLogs(entries)
    .map((entry) => {
      const level = entry.level && entry.level !== "info" ? `log-${entry.level}` : "";
      return `<div><time>${fmt.stamp(entry.t)}</time><em>${escapeHtml(
        entry.stage || "",
      )}</em><span class="${level}">${escapeHtml(entry.message || "")}</span></div>`;
    })
    .join("");
}

export function detailRows(entries) {
  return (
    normalizeLogs(entries)
      .map((entry) => {
        const level = entry.level === "error" ? "log-error" : "";
        return `<div class="${level}"><span class="log-time">${fmt.stamp(
          entry.t,
        )}</span> <span class="log-stage">${escapeHtml(entry.stage || "")}</span> ${escapeHtml(
          entry.message || "",
        )}</div>`;
      })
      .join("") || "—"
  );
}
