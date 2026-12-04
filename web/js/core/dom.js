/* Tiny DOM helpers shared by every feature module. */

export const $ = (selector, root = document) => root.querySelector(selector);

export const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

export function escapeHtml(value) {
  return String(value).replace(
    /[&<>"']/g,
    (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]),
  );
}

export function on(selector, event, handler, root = document) {
  const node = $(selector, root);
  if (node) node.addEventListener(event, handler);
  return node;
}

export function show(selector, visible = true) {
  const node = $(selector);
  if (node) node.hidden = !visible;
  return node;
}

export function text(selector, value) {
  const node = $(selector);
  if (node) node.textContent = value;
  return node;
}

export function width(selector, ratio, minimum = 2) {
  const node = $(selector);
  if (node) node.style.width = `${Math.max(minimum, Math.min(1, Number(ratio) || 0) * 100)}%`;
  return node;
}

export function activeValue(selector, key) {
  return $(`${selector} .seg.is-active`)?.dataset[key] || "";
}

export function selectSegments(selector, key, value) {
  $$(`${selector} .seg`).forEach((seg) => seg.classList.toggle("is-active", seg.dataset[key] === value));
}
