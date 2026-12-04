/* Backend calls: one place that knows the error envelope and the 401 rule. */

let unauthorizedHandler = () => {};

export function onUnauthorized(handler) {
  unauthorizedHandler = handler;
}

export async function api(url, options = {}) {
  const response = await fetch(url, options);
  let payload = null;
  const type = response.headers.get("content-type") || "";
  if (type.includes("application/json")) {
    payload = await response.json().catch(() => null);
  }
  if (!response.ok) {
    if (response.status === 401 && !url.includes("/api/auth/login")) unauthorizedHandler();
    const detail = payload && (payload.detail || payload.error);
    throw new Error(typeof detail === "string" ? detail : `请求失败 (${response.status})`);
  }
  return payload;
}

export function postJson(url, body, options = {}) {
  return api(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
    ...options,
  });
}

export function putJson(url, body, options = {}) {
  return api(url, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
    ...options,
  });
}

/** Backend errors are already Chinese; only paper over transport-level noise. */
export function reasonText(error, fallback) {
  const message = String(error?.message || "").trim();
  if (!message || /^not found$/i.test(message) || /^请求失败 \(\d{3}\)$/.test(message)) {
    return fallback;
  }
  return message;
}
