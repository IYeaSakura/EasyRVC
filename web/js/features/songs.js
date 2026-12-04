/* Get-song tab: search Bilibili / NetEase / QQ / Kugou, fetch, clip, cover.

   The heavy lifting happens on the compute node; this module only drives the
   API and renders the result. In relay mode the same endpoints are served by
   the relay, which forwards the work to an agent. */

import { api, postJson, reasonText } from "../core/api.js";
import { $, $$, escapeHtml, on } from "../core/dom.js";
import { fmt } from "../core/format.js";
import { state } from "../core/state.js";
import { toast } from "../core/toast.js";
import { activateTab, onTabEnter } from "../nav.js";
import { openSettingsSection } from "./settings.js";

const POLL_MS = 900;

const PLATFORM_KEY = "easyrvc.songSources";

function songs() {
  return state.songs;
}

/* ------------------------------------------------------------------ sources */
export async function loadSongSources() {
  const box = $("#songSources");
  const hint = $("#songSourceHint");
  const retry = $("#songSourcesRetry");
  if (hint) hint.textContent = "检测音源中…";
  if (retry) retry.hidden = true;
  try {
    const payload = await api("/api/songs/sources");
    const sources = payload.sources || [];
    songs().enabled = Boolean(payload.enabled);
    songs().sources = sources;
    if (box) {
      const picked = new Set(savedSources(sources));
      box.innerHTML = sources.length
        ? sources.map((source) => sourceChip(source, picked.has(source.id))).join("")
        : `<span class="empty-note">没有可用的音源</span>`;
      box.querySelectorAll("input[type=checkbox]").forEach((input) =>
        input.addEventListener("change", () => {
          syncSourceChip(input);
          persistSources();
          updateSourceHint();
        }),
      );
    }
    if ($("#songSearchBtn")) $("#songSearchBtn").disabled = !songs().enabled;
    if ($("#songQuery")) $("#songQuery").disabled = !songs().enabled;
    updateSourceHint();
    // 设置页的摘要也吃这份数据，谁先加载完都算数
    document.dispatchEvent(new CustomEvent("easyrvc:songs"));
    return payload;
  } catch (error) {
    songs().sources = [];
    if (box) {
      box.innerHTML = `<span class="empty-note">音源检测失败：${escapeHtml(
        reasonText(error, "取歌接口不可用，请确认后端已更新并重启"),
      )}</span>`;
    }
    if (hint) hint.textContent = "音源检测失败";
    if (retry) retry.hidden = false;
    if ($("#songSearchBtn")) $("#songSearchBtn").disabled = true;
    return null;
  }
}

function sourceChip(source, picked) {
  const off = source.enabled === false;
  const checked = !off && picked;
  return `<label class="song-source${off ? " is-off" : ""}${checked ? " is-on" : ""}" title="${escapeHtml(source.note || "")}">
    <input type="checkbox" value="${escapeHtml(source.id)}"${checked ? " checked" : ""}${off ? " disabled" : ""}>
    <i aria-hidden="true"></i><span>${escapeHtml(source.label || source.id)}</span>
  </label>`;
}

function syncSourceChip(input) {
  const chip = input.closest(".song-source");
  if (chip) chip.classList.toggle("is-on", input.checked);
}

function updateSourceHint() {
  const hint = $("#songSourceHint");
  if (!hint) return;
  if (!songs().enabled) {
    hint.textContent = "取歌已关闭（EASYRVC_SONG_FETCH=0）";
    return;
  }
  const usable = songs().sources.filter((source) => source.enabled !== false).length;
  hint.textContent = usable
    ? `已选 ${selectedSources().length}/${usable} 个音源`
    : "没有可用的音源";
}

function savedSources(sources) {
  let saved = [];
  try {
    saved = JSON.parse(localStorage.getItem(PLATFORM_KEY) || "[]") || [];
  } catch {
    saved = [];
  }
  const known = sources.filter((source) => source.enabled !== false).map((source) => source.id);
  const kept = saved.filter((id) => known.includes(id));
  return kept.length ? kept : known;
}

function persistSources() {
  const picked = selectedSources();
  try {
    localStorage.setItem(PLATFORM_KEY, JSON.stringify(picked));
  } catch {
    /* ignore */
  }
}

function selectedSources() {
  return $$("#songSources input[type=checkbox]")
    .filter((input) => input.checked)
    .map((input) => input.value);
}

/* ------------------------------------------------------------------- search */
export async function searchSongs() {
  const input = $("#songQuery");
  const query = (input?.value || "").trim();
  if (!query) {
    toast("输入歌名、歌手或链接", "error");
    input?.focus();
    return;
  }
  if (!songs().enabled) {
    toast("取歌功能已关闭", "error");
    return;
  }
  const button = $("#songSearchBtn");
  button.disabled = true;
  const label = $("#songSearchLabel");
  if (label) label.textContent = "搜索中…";
  songs().query = query;
  $("#songResults").innerHTML = `<div class="empty-note">正在各平台搜索…</div>`;
  const hint = $("#songResultHint");
  if (hint) hint.textContent = "";
  try {
    const payload = await postJson("/api/songs/search", {
      query,
      sources: selectedSources(),
      limit: 12,
    });
    renderSearch(await settleSearch(payload.search));
  } catch (error) {
    const message = reasonText(error, "搜索失败：取歌接口不可用，请确认后端已更新并重启");
    $("#songResults").innerHTML = `<div class="empty-note">${escapeHtml(message)}</div>`;
    toast(message, "error");
  } finally {
    button.disabled = !songs().enabled;
    if (label) label.textContent = "搜索";
  }
}

/** A search may still be pending when the relay has no agent awake yet. */
async function settleSearch(search) {
  let current = search;
  for (let i = 0; i < 20 && current && !["done", "failed", "cancelled"].includes(current.status); i += 1) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    const payload = await api(`/api/songs/search/${current.id}`);
    current = payload.search;
  }
  return current;
}

function renderSearch(search) {
  const box = $("#songResults");
  const hint = $("#songResultHint");
  if (!search) {
    box.innerHTML = `<div class="empty-note">搜索没有返回结果</div>`;
    return;
  }
  if (search.status === "failed" || search.error) {
    box.innerHTML = `<div class="empty-note">${escapeHtml(search.error || "搜索失败")}</div>`;
    return;
  }
  if (search.status !== "done") {
    box.innerHTML = `<div class="empty-note">算力节点还没空出时间搜索，稍后重试</div>`;
    return;
  }
  const results = search.results || [];
  songs().results = results;
  const failures = Object.entries(search.errors || {});
  if (!results.length) {
    const detail = failures.length
      ? failures.map(([id, msg]) => `${escapeHtml(id)}：${escapeHtml(msg)}`).join("<br>")
      : "换个关键词、只留一个音源，或者直接粘贴歌曲链接试试";
    box.innerHTML = `<div class="empty-note"><strong>没有找到结果</strong><br>${detail}</div>`;
    if (hint) hint.textContent = "0 条";
    return;
  }
  box.innerHTML = results
    .map((hit, index) => {
      const duration = hit.duration ? fmt.duration(hit.duration) : "—";
      return `<button type="button" class="song-hit" data-index="${index}">
        <div class="song-hit-main">
          <strong>${escapeHtml(hit.title || "未命名")}</strong>
          <span>${escapeHtml(hit.artist || "未知歌手")} · ${escapeHtml(hit.platform_label || hit.platform)} · ${duration}</span>
        </div>
        <span class="song-hit-action">取这首歌</span>
      </button>`;
    })
    .join("");
  box.querySelectorAll(".song-hit").forEach((row) => {
    row.addEventListener("click", () => fetchSong(Number(row.dataset.index)));
  });
  if (hint) {
    hint.textContent = failures.length
      ? `${results.length} 条 · ${failures.map(([id]) => id).join("、")} 没响应`
      : `${results.length} 条`;
  }
}

/* -------------------------------------------------------------------- fetch */
export async function fetchSong(index) {
  const hit = songs().results[index];
  if (!hit) return;
  const start = Number($("#songStart").value || 0);
  const duration = Number($("#songDuration").value || 0);
  if (duration && duration < 1) {
    toast("片段时长至少 1 秒", "error");
    return;
  }
  $("#songResult").hidden = true;
  $("#songEmpty").hidden = true;
  $("#songProgress").hidden = false;
  $("#songStage").textContent = "正在排队取歌…";
  $("#songFill").style.width = "4%";
  $("#songPercent").textContent = "4%";
  try {
    const payload = await postJson("/api/songs/fetch", {
      url: hit.url,
      platform: hit.platform,
      song_id: hit.song_id || "",
      album_id: hit.album_id || "",
      title: hit.title || "",
      artist: hit.artist || "",
      query: songs().query,
      start,
      duration,
      sources: selectedSources(),
    });
    songs().job = payload.job;
    await pollFetch(payload.job.id);
  } catch (error) {
    $("#songProgress").hidden = true;
    $("#songEmpty").hidden = false;
    toast(error.message, "error");
  }
}

async function pollFetch(jobId) {
  let job = songs().job;
  while (job && !["done", "failed", "cancelled"].includes(job.status)) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    job = await api(`/api/jobs/${jobId}`);
    songs().job = job;
    const progress = Math.max(0.04, Number(job.progress || 0));
    $("#songFill").style.width = `${progress * 100}%`;
    $("#songPercent").textContent = fmt.pct(progress);
    $("#songStage").textContent = job.stage || "取歌中…";
  }
  $("#songProgress").hidden = true;
  if (job?.status === "done") {
    renderFetch(job);
    toast("取歌完成", "success");
    loadSongHistory();
  } else {
    if ($("#songResult").hidden) $("#songEmpty").hidden = false;
    toast(job?.error || "取歌失败", "error");
  }
}

function renderFetch(job) {
  const song = (job.metrics || {}).song || {};
  const audioUrl = job.audio_url || `/api/jobs/${job.id}/audio`;
  const mp3Url = job.mp3_url || `/api/jobs/${job.id}/audio?format=mp3`;
  $("#songTitle").textContent = song.title || job.input_name || "取歌结果";
  $("#songMeta").textContent = [
    song.artist,
    song.platform_label || song.platform,
    song.clip_seconds ? `片段 ${fmt.duration(song.clip_seconds)}` : "",
    `${fmt.sec(song.duration ?? job.input_duration, 1)}`,
    job.metrics?.output_sr ? `${job.metrics.output_sr} Hz` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  $("#songAudio").src = audioUrl;
  $("#songDownloadWav").href = audioUrl;
  $("#songDownloadMp3").href = mp3Url;
  $("#songSourceLink").href = song.source_url || "#";
  $("#songSourceLink").hidden = !song.source_url;
  $("#songJobId").textContent = job.id;
  const attempts = song.attempts || [];
  $("#songAttempts").innerHTML = attempts.length
    ? attempts
        .map(
          (attempt) =>
            `<div class="song-attempt ${attempt.ok ? "is-good" : "is-bad"}"><span>${escapeHtml(attempt.platform)}</span><strong>${attempt.ok ? "成功" : escapeHtml(attempt.error || "失败")}</strong></div>`,
        )
        .join("")
    : "";
  $("#songResult").hidden = false;
  $("#songResult").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

/* ------------------------------------------------------------------- cover */
async function coverFromSong() {
  const jobId = songs().job?.id;
  if (!jobId) return;
  const button = $("#songCoverBtn");
  button.disabled = true;
  const model = $("#modelSelect")?.value || "feiyu";
  try {
    const form = new FormData();
    form.append("model_id", model);
    form.append("device", "gpu");
    form.append("f0_device", "cpu");
    const payload = await api(`/api/jobs/${jobId}/convert`, { method: "POST", body: form });
    toast("已加入翻唱队列", "success");
    const { openConvertJob } = await import("./convert.js");
    await openConvertJob(payload.job.id);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

/* ----------------------------------------------------------------- history */
export async function loadSongHistory() {
  const box = $("#songHistory");
  if (!box) return;
  try {
    const payload = await api("/api/songs/history?limit=8");
    const jobs = (payload.jobs || []).filter((job) => job.status === "done");
    box.innerHTML = jobs.length
      ? jobs
          .map((job) => {
            const song = (job.metrics || {}).song || {};
            return `<div class="song-history-item" data-song-job="${job.id}">
              <div><strong>${escapeHtml(song.title || job.input_name || "取歌")}</strong><small>${escapeHtml(song.artist || song.platform_label || "")} · ${fmt.time(job.created_at)}</small></div>
              <small>${fmt.sec(song.duration ?? job.input_duration, 0)}</small>
            </div>`;
          })
          .join("")
      : `<div class="empty-note">还没有取过歌</div>`;
    box.querySelectorAll("[data-song-job]").forEach((row) => {
      row.addEventListener("click", () => openSongJob(row.dataset.songJob));
    });
  } catch {
    box.innerHTML = `<div class="empty-note">读取失败</div>`;
  }
}

async function openSongJob(jobId) {
  try {
    const job = await api(`/api/jobs/${jobId}`);
    songs().job = job;
    renderFetch(job);
  } catch (error) {
    toast(error.message, "error");
  }
}

/* ------------------------------------------------------------------ binding */
function syncClearButton() {
  const input = $("#songQuery");
  const clear = $("#songQueryClear");
  if (clear) clear.hidden = !(input?.value || "").trim();
}

export function bindSongs() {
  if (!$("#tab-songs")) return;
  on("#songSearchForm", "submit", (event) => {
    event.preventDefault();
    searchSongs();
  });
  on("#songQuery", "input", syncClearButton);
  on("#songQueryClear", "click", () => {
    const input = $("#songQuery");
    if (!input) return;
    input.value = "";
    syncClearButton();
    input.focus();
  });
  on("#songSourcesRetry", "click", loadSongSources);
  on("#songCredsBtn", "click", () => {
    activateTab("settings");
    openSettingsSection("songs");
  });
  on("#songCoverBtn", "click", coverFromSong);
  on("#songHistoryRefresh", "click", loadSongHistory);
  syncClearButton();
  // 设置页存了新的 Cookie，音源状态里的「已配置 Cookie」要跟着变
  document.addEventListener("easyrvc:credentials", () => loadSongSources());
  onTabEnter("songs", () => {
    // 搜索是这个页签的入口动作，进来就把光标放好（已有内容时不打断）
    const input = $("#songQuery");
    if (input && !input.disabled && !input.value && document.activeElement !== input) {
      input.focus({ preventScroll: true });
    }
  });
}
