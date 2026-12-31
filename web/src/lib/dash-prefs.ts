export type DashTab = "overview" | "review" | "analytics" | "sectors" | "signals" | "quant" | "control";
export type FeedDensity = "comfortable" | "compact";
export type FeedTimeMode = "relative" | "absolute";

export type DashPrefs = {
  tab: DashTab;
  reviewDays: 1 | 3 | 7;
  analyticsDays: 7 | 14 | 30;
  category: string;
  pollingPaused: boolean;
  feedDensity: FeedDensity;
  feedTimeMode: FeedTimeMode;
};

const KEY = "ai-stock-dash-prefs-v4";

const TABS: DashTab[] = ["overview", "review", "analytics", "sectors", "signals", "quant", "control"];

export function normalizeAnalyticsDays(days: number): 7 | 14 | 30 {
  if (days <= 7) return 7;
  if (days <= 14) return 14;
  return 30;
}

export function normalizeReviewDays(days: number): 1 | 3 | 7 {
  if (days <= 1) return 1;
  if (days <= 3) return 3;
  return 7;
}

export function defaultPrefs(): DashPrefs {
  return {
    tab: "overview",
    reviewDays: 7,
    analyticsDays: 30,
    category: "",
    pollingPaused: false,
    feedDensity: "comfortable",
    feedTimeMode: "absolute",
  };
}

export function loadPrefs(): DashPrefs {
  const base = defaultPrefs();
  if (typeof window === "undefined") return base;
  try {
    const raw =
      window.localStorage.getItem(KEY) ||
      window.localStorage.getItem("ai-stock-dash-prefs-v3") ||
      window.localStorage.getItem("ai-stock-dash-prefs-v2");
    if (!raw) return base;
    const parsed = JSON.parse(raw) as Partial<DashPrefs>;
    const density =
      parsed.feedDensity === "compact" || parsed.feedDensity === "comfortable"
        ? parsed.feedDensity
        : base.feedDensity;
    const timeMode =
      parsed.feedTimeMode === "relative" || parsed.feedTimeMode === "absolute"
        ? parsed.feedTimeMode
        : base.feedTimeMode;
    return {
      tab: TABS.includes(parsed.tab as DashTab) ? (parsed.tab as DashTab) : base.tab,
      reviewDays: normalizeReviewDays(Number(parsed.reviewDays ?? base.reviewDays)),
      analyticsDays: normalizeAnalyticsDays(Number(parsed.analyticsDays ?? base.analyticsDays)),
      category: typeof parsed.category === "string" ? parsed.category : "",
      pollingPaused: Boolean(parsed.pollingPaused),
      feedDensity: density,
      feedTimeMode: timeMode,
    };
  } catch {
    return base;
  }
}

export function savePrefs(prefs: DashPrefs) {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(KEY, JSON.stringify(prefs));
  } catch {
    /* ignore quota */
  }
}

export function prefsFromUrl(search: string): Partial<DashPrefs> {
  const sp = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  const out: Partial<DashPrefs> = {};
  const tab = sp.get("tab");
  if (tab && TABS.includes(tab as DashTab)) out.tab = tab as DashTab;
  if (sp.has("days")) {
    const d = Number(sp.get("days"));
    if (Number.isFinite(d)) {
      out.reviewDays = normalizeReviewDays(d);
      out.analyticsDays = normalizeAnalyticsDays(d);
    }
  }
  if (sp.has("cat")) out.category = sp.get("cat") || "";
  return out;
}

export function writePrefsToUrl(prefs: DashPrefs) {
  if (typeof window === "undefined") return;
  const sp = new URLSearchParams(window.location.search);
  sp.set("tab", prefs.tab);
  sp.set("days", String(prefs.tab === "analytics" ? prefs.analyticsDays : prefs.reviewDays));
  if (prefs.category) sp.set("cat", prefs.category);
  else sp.delete("cat");
  const next = `${window.location.pathname}?${sp.toString()}`;
  window.history.replaceState(null, "", next);
}
