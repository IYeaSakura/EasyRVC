/* Waveform drawing on <canvas> elements. */

import { $ } from "./dom.js";
import { state } from "./state.js";

export async function drawFromArrayBuffer(buffer, canvas, color) {
  try {
    if (!state.audioCtx) {
      state.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    }
    const decoded = await state.audioCtx.decodeAudioData(buffer.slice(0));
    const peaks = computePeaks(decoded.getChannelData(0), 520);
    drawPeaks(canvas, peaks, color);
    return { peaks, duration: decoded.duration };
  } catch {
    drawPlaceholder(canvas, color);
    return null;
  }
}

export function computePeaks(samples, buckets) {
  const peaks = [];
  const size = Math.max(1, Math.floor(samples.length / buckets));
  for (let i = 0; i < buckets; i += 1) {
    let peak = 0;
    const start = i * size;
    for (let j = 0; j < size; j += 1) peak = Math.max(peak, Math.abs(samples[start + j] || 0));
    peaks.push(peak);
  }
  const top = Math.max(...peaks, 0.0001);
  return peaks.map((p) => p / top);
}

export function setupCanvas(canvas) {
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const width = Math.max(1, Math.floor(rect.width * dpr));
  const height = Math.max(1, Math.floor((rect.height || 80) * dpr));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, rect.width, height / dpr);
  return { ctx, width: rect.width, height: height / dpr };
}

export function drawPeaks(canvas, peaks, color) {
  if (!canvas || !peaks?.length) return;
  const { ctx, width, height } = setupCanvas(canvas);
  const middle = height / 2;
  const barWidth = Math.max(1, (width / peaks.length) * 0.72);
  const gap = width / peaks.length;
  ctx.fillStyle = color;
  ctx.globalAlpha = 0.9;
  peaks.forEach((peak, index) => {
    const amplitude = Math.max(1.2, Math.pow(peak, 0.8) * (height * 0.43));
    ctx.fillRect(index * gap, middle - amplitude, barWidth, amplitude * 2);
  });
  ctx.globalAlpha = 0.18;
  ctx.fillStyle = color;
  ctx.fillRect(0, middle, width, 1);
}

export function drawPlaceholder(canvas, color) {
  const peaks = Array.from(
    { length: 180 },
    (_, index) => 0.15 + Math.abs(Math.sin(index * 0.43)) * 0.35,
  );
  drawPeaks(canvas, peaks, color);
}

export function clearCanvas(canvas) {
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
}

export function redrawCanvases() {
  if (state.inputPeaks) drawPeaks($("#inputWave"), state.inputPeaks, "#38bdf8");
  if (state.outputPeaks) drawPeaks($("#resultWave"), state.outputPeaks, "#2dd4bf");
  if (state.job?.metrics?.waveform && !state.outputPeaks) {
    state.outputPeaks = state.job.metrics.waveform;
    drawPeaks($("#resultWave"), state.outputPeaks, "#2dd4bf");
  }
}

export async function drawFromUrl(url, canvas, color) {
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error("no input");
    await drawFromArrayBuffer(await response.arrayBuffer(), canvas, color);
  } catch {
    drawPlaceholder(canvas, color);
  }
}

const ACCEPTED = [".wav", ".mp3", ".flac", ".ogg", ".oga"];

export function validateAudioFile(file, maxBytes = 80 * 1024 * 1024) {
  const suffix = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
  if (!ACCEPTED.includes(suffix)) {
    return `不支持 ${suffix || "该"} 格式，请上传 WAV / MP3 / FLAC / OGG`;
  }
  if (file.size > maxBytes) return `文件超过 ${Math.round(maxBytes / 1024 / 1024)} MB 上限`;
  return null;
}
