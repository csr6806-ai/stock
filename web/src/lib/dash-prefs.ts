export type DashTab = "overview" | "review" | "analytics";

export type DashPrefs = {
  tab: DashTab;
  reviewDays: 1 | 3 | 7;
  analyticsDays: 7 | 14 | 30;
  category: string;
  pollingPaused: boolean;
};

const KEY = "ai-stock-dash-prefs-v2";

const TABS: DashTab[] = ["overview", "review", "analytics"];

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
  };
}

export function loadPrefs(): DashPrefs {
  const base = defaultPrefs();
  if (typeof window === "undefined") return base;
  try {
    const raw = window.localStorage.getItem(KEY);
    if (!raw) return base;
    const parsed = JSON.parse(raw) as Partial<DashPrefs>;
    return {
      tab: TABS.includes(parsed.tab as DashTab) ? (parsed.tab as DashTab) : base.tab,
      reviewDays: normalizeReviewDays(Number(parsed.reviewDays ?? base.reviewDays)),
      analyticsDays: normalizeAnalyticsDays(Number(parsed.analyticsDays ?? base.analyticsDays)),
      category: typeof parsed.category === "string" ? parsed.category : "",
      pollingPaused: Boolean(parsed.pollingPaused),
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
      // review days are 1/3/7; analytics uses same param when on analytics tab —
      // store both normalized candidates; caller picks by tab.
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
