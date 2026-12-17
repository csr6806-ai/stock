/** Relative freshness label for dashboard as_of timestamps. */
export function formatRelativeAsOf(iso?: string, nowMs = Date.now()): string {
  if (!iso) return "-";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return iso.slice(0, 19);
  const sec = Math.max(0, Math.floor((nowMs - t) / 1000));
  if (sec < 15) return "방금";
  if (sec < 60) return `${sec}초 전`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min}분 전`;
  const hr = Math.floor(min / 60);
  if (hr < 48) return `${hr}시간 전`;
  return iso.slice(0, 16).replace("T", " ");
}
