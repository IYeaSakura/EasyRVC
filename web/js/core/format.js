/* Number, byte and time formatting used across the UI. */

export const fmt = {
  sec(value, digits = 2) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
    const n = Number(value);
    if (n >= 60) {
      const m = Math.floor(n / 60);
      const s = n - m * 60;
      return `${m}m ${s.toFixed(1)}s`;
    }
    return `${n.toFixed(digits)}s`;
  },
  // Kept as an alias: several call sites read more naturally as fmt.seconds.
  seconds(value, digits = 2) {
    return fmt.sec(value, digits);
  },
  clock(seconds) {
    const n = Math.max(0, Math.floor(seconds));
    return `${String(Math.floor(n / 60)).padStart(2, "0")}:${String(n % 60).padStart(2, "0")}`;
  },
  rtf(value) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "—";
    return Number(value).toFixed(3);
  },
  mb(value) {
    if (value === null || value === undefined) return "—";
    return `${Math.round(Number(value))} MB`;
  },
  pct(value) {
    return `${Math.round(Number(value || 0) * 100)}%`;
  },
  bytes(value) {
    if (!value) return "—";
    if (value > 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
    return `${(value / 1024).toFixed(0)} KB`;
  },
  time(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      return d.toLocaleString("zh-CN", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      });
    } catch {
      return iso;
    }
  },
  stamp(iso) {
    if (!iso) return "--:--:--";
    try {
      return new Date(iso).toLocaleTimeString("zh-CN", { hour12: false });
    } catch {
      return "--:--:--";
    }
  },
  duration(seconds) {
    const n = Math.max(0, Math.round(Number(seconds) || 0));
    return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;
  },
};

export function deviceLabel(device) {
  return device === "gpu" ? "GPU" : "CPU";
}

export function statusLabel(status) {
  return (
    {
      done: "成功",
      failed: "失败",
      cancelled: "已取消",
      interrupted: "中断",
      running: "运行中",
      queued: "排队",
    }[status] || status
  );
}
