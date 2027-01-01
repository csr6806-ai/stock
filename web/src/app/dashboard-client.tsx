"use client";

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { useRouter } from "next/navigation";
import { formatRelativeAsOf } from "@/lib/relative-time";
import { dashboardVersionLabel } from "@/lib/dashboard-version";
import {
  botIsOk,
  botStatusLabel,
  categoryLabel,
  deferPriorityLabel,
  deferReasonLabel,
  plainKorean,
  positionStatusLabel,
  stageLabel,
  warningLabel,
} from "@/lib/ui-labels";
import {
  defaultPrefs,
  loadPrefs,
  normalizeAnalyticsDays,
  prefsFromUrl,
  savePrefs,
  writePrefsToUrl,
  type DashPrefs,
  type FeedDensity,
  type FeedTimeMode,
} from "@/lib/dash-prefs";
import { UsSectorHeatmap, type SectorTile, type SectorWorkbook } from "@/components/us-sector-heatmap";
import { SignalAnalyticsPanel, type SignalTagRow } from "@/components/signal-analytics-panel";
import { ControlTowerPanel, type ControlCommandRow } from "@/components/control-tower-panel";
import { QuantLabPanel, type QuantLabPayload } from "@/components/quant-lab-panel";

type Overview = {
  active_stop_count?: number;
  buys_today?: number;
  sells_today?: number;
  guard_blocks_today?: number;
  latest_briefing?: string;
  as_of?: string;
  data_warning?: string;
  bot?: { active?: string };
  memory?: { mem_available_mb?: number; mem_total_mb?: number };
};

type Position = {
  name?: string;
  pnl_pct?: number | null;
  stage?: number;
  status?: string;
  entry_price?: number;
  last_price?: number;
};

type EventRow = {
  ts?: string;
  category?: string;
  title?: string;
  body?: string;
};

type Analytics = {
  days?: number;
  daily_pnl?: { date: string; pnl: number; cum_pnl: number }[];
  guard_reasons?: { reason: string; count: number }[];
  win_rate?: number | null;
  total_pnl?: number | null;
  n_trips?: number;
  data_warning?: string;
};

const ANALYTICS_DAYS = [7, 14, 30] as const;
type AnalyticsDays = (typeof ANALYTICS_DAYS)[number];

type ToastState = { id: number; text: string; category: string } | null;

function pnlHeatClass(pnl: number | null | undefined): string {
  if (pnl == null || Number.isNaN(pnl)) return "";
  if (pnl <= -5) return "pnl-heat pnl-heat-strong-down";
  if (pnl < 0) return "pnl-heat pnl-heat-down";
  if (pnl >= 5) return "pnl-heat pnl-heat-strong-up";
  if (pnl > 0) return "pnl-heat pnl-heat-up";
  return "";
}

function catBadgeClass(cat?: string): string {
  const c = String(cat || "").toUpperCase();
  if (c === "BUY") return "cat-badge token-buy";
  if (c === "SELL" || c === "STOP") return "cat-badge token-sell";
  if (c === "SCHEDULE") return "cat-badge token-schedule";
  if (c === "DEPLOY") return "cat-badge token-deploy";
  return "cat-badge";
}

type ReviewRecord = {
  at?: string;
  date?: string;
  name?: string;
  status?: string;
  status_label?: string;
  action?: string;
  detail?: string;
  reason?: string;
  reason_detail?: string;
  next_action?: string;
  priority?: string;
  budget_blocked_krw?: number | null;
  chase_pct?: number | null;
  effective_rr?: number | null;
  qty?: number;
  steps?: number;
  close_vs_plan_pct?: number | null;
  blocked_notional?: number;
};

type ReviewSide = {
  total?: number;
  amended?: number;
  cancelled?: number;
  filled?: number;
  exhausted?: number;
  cancelled_rr?: number;
  cancelled_stale?: number;
  cancelled_vwap?: number;
  cancelled_safety?: number;
  avg_chase_pct?: number | null;
  avg_rr?: number | null;
  blocked_notional?: number;
  reordered?: number;
  reorder_failed?: number;
  session_end?: number;
  executed?: number;
  escalated_sell?: number;
  invalidated_rebound?: number;
  budget_deferred?: number;
  records?: ReviewRecord[];
};

type Review = {
  days?: number;
  buy?: ReviewSide;
  sell?: ReviewSide;
  deferred?: ReviewSide;
  summary_lines?: string[];
  data_warning?: string;
  as_of?: string;
};

type TabId = "overview" | "review" | "analytics" | "sectors" | "signals" | "quant" | "control";

const CATS = [
  { id: "", label: "전체" },
  { id: "BUY", label: "매수" },
  { id: "SELL", label: "매도/손절" },
  { id: "SCHEDULE", label: "일정·추천" },
  { id: "DEPLOY", label: "배포/오류" },
];

const TABS: { id: TabId; label: string }[] = [
  { id: "overview", label: "개요" },
  { id: "review", label: "매수·매도 복기" },
  { id: "analytics", label: "분석" },
  { id: "sectors", label: "미국 섹터" },
  { id: "signals", label: "신호 성과" },
  { id: "quant", label: "전략 검증" },
  { id: "control", label: "제어" },
];

const POLL_MS = 4000;

const REVIEW_DAYS = [1, 3, 7] as const;
type ReviewDays = (typeof REVIEW_DAYS)[number];

const BUY_STATUS: Record<string, string> = {
  amended: "정정",
  cancelled: "가드취소",
  cancelled_rr: "손익비 부족 취소",
  cancelled_stale: "시세 지연 취소",
  cancelled_vwap: "평균가 이탈 취소",
  cancelled_safety: "변동성완화 취소",
  filled: "체결",
  exhausted: "한도초과",
};

const SELL_STATUS: Record<string, string> = {
  filled: "체결",
  reordered: "재주문",
  reorder_failed: "재주문 실패",
  exhausted: "한도초과",
  session_end: "장종료",
};

const DEFER_STATUS: Record<string, string> = {
  executed: "유예 후 실행",
  escalated_sell: "긴급매도 전환",
  escalated_drop: "긴급매도 전환",
  invalidated_rebound: "반등으로 유예 취소",
  budget_deferred: "매도한도 초과 보류",
  recheck: "재확인 대기",
  hold_cancel: "보유로 취소",
};

function statusLabel(map: Record<string, string>, status?: string) {
  if (!status) return "-";
  return plainKorean(map[status] || "기타 상태");
}

function statusTone(status?: string): string {
  if (!status) return "";
  if (/(fail|cancel|exhaust)/i.test(status)) return "tone-bad";
  if (/(escalat)/i.test(status)) return "tone-warn";
  if (/(fill|amend|execut|reorder$)/i.test(status)) return "tone-ok";
  if (/rebound|budget/i.test(status)) return "tone-info";
  return "";
}

function formatFeedTs(ts: string | undefined, mode: FeedTimeMode, nowMs: number): string {
  if (!ts) return "-";
  if (mode === "relative") return formatRelativeAsOf(ts, nowMs);
  return ts.slice(0, 19);
}

function uniqueStatuses(rows: ReviewRecord[], labelMap: Record<string, string>): string[] {
  const set = new Set<string>();
  for (const r of rows) {
    const s = String(r.status || "").trim();
    if (s) set.add(s);
  }
  return Array.from(set).sort((a, b) => {
    const la = labelMap[a] || a;
    const lb = labelMap[b] || b;
    return la.localeCompare(lb, "ko");
  });
}

function filterByStatus(rows: ReviewRecord[], statuses: string[]): ReviewRecord[] {
  if (!statuses.length) return rows;
  const set = new Set(statuses);
  return rows.filter((r) => set.has(String(r.status || "")));
}

function toggleStatus(list: string[], status: string): string[] {
  return list.includes(status) ? list.filter((s) => s !== status) : [...list, status];
}

export function DashboardClient() {
  const router = useRouter();
  const [hydrated, setHydrated] = useState(false);
  const [tab, setTab] = useState<TabId>("overview");
  const [overview, setOverview] = useState<Overview>({});
  const [positions, setPositions] = useState<Position[]>([]);
  const [posWarn, setPosWarn] = useState("");
  const [posSort, setPosSort] = useState<"default" | "pnl_asc" | "pnl_desc">("pnl_asc");
  const [posStatus, setPosStatus] = useState("");
  const [posNameQ, setPosNameQ] = useState("");
  const [events, setEvents] = useState<EventRow[]>([]);
  const [eventsWarn, setEventsWarn] = useState("");
  const [eventsLoading, setEventsLoading] = useState(true);
  const [eventsBootstrapped, setEventsBootstrapped] = useState(false);
  const [expandedBodies, setExpandedBodies] = useState<Record<string, boolean>>({});
  const [analytics, setAnalytics] = useState<Analytics>({});
  const [sectors, setSectors] = useState<SectorTile[]>([]);
  const [sectorWarn, setSectorWarn] = useState("");
  const [sectorBook, setSectorBook] = useState<SectorWorkbook>({});
  const [signalTags, setSignalTags] = useState<SignalTagRow[]>([]);
  const [signalWarn, setSignalWarn] = useState("");
  const [commands, setCommands] = useState<ControlCommandRow[]>([]);
  const [controlWarn, setControlWarn] = useState("");
  const [quantLab, setQuantLab] = useState<QuantLabPayload>({});
  const [quantWarn, setQuantWarn] = useState("");
  const [analyticsDays, setAnalyticsDays] = useState<AnalyticsDays>(30);
  const [review, setReview] = useState<Review>({});
  const [reviewDays, setReviewDays] = useState<ReviewDays>(7);
  const [buyStatusesSel, setBuyStatusesSel] = useState<string[]>([]);
  const [sellStatusesSel, setSellStatusesSel] = useState<string[]>([]);
  const [deferStatusesSel, setDeferStatusesSel] = useState<string[]>([]);
  const [category, setCategory] = useState("");
  const [q, setQ] = useState("");
  const [qDebounced, setQDebounced] = useState("");
  const [error, setError] = useState("");
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [lastFetchMs, setLastFetchMs] = useState(() => Date.now());
  const [pollingPaused, setPollingPaused] = useState(false);
  const [pageHidden, setPageHidden] = useState(false);
  const [copyMsg, setCopyMsg] = useState("");
  const [briefingOpen, setBriefingOpen] = useState(false);
  const [toast, setToast] = useState<ToastState>(null);
  const [feedDensity, setFeedDensity] = useState<FeedDensity>("comfortable");
  const [feedTimeMode, setFeedTimeMode] = useState<FeedTimeMode>("absolute");
  const [stickyElevated, setStickyElevated] = useState(false);
  const [showScrollTop, setShowScrollTop] = useState(false);
  const seenEventKeyRef = useRef<string>("");
  const etagRef = useRef<Record<string, string>>({});
  const bottomTabsRef = useRef<HTMLDivElement | null>(null);

  const refresh = useCallback(async () => {
    const showSpinner = !eventsBootstrapped;
    try {
      if (showSpinner) setEventsLoading(true);
      const pull = (url: string) => {
        const headers: Record<string, string> = {};
        const tag = etagRef.current[url];
        if (tag) headers["If-None-Match"] = tag;
        return fetch(url, { headers });
      };
      const overviewUrl = "/api/overview";
      const positionsUrl = "/api/positions";
      const analyticsUrl = `/api/analytics?days=${analyticsDays}`;
      const reviewUrl = `/api/review?days=${reviewDays}`;
      const eventsUrl = `/api/events?limit=80&category=${encodeURIComponent(category)}&q=${encodeURIComponent(qDebounced)}`;
      const pulseUrl = `/api/pulse?category=${encodeURIComponent(category)}&q=${encodeURIComponent(qDebounced)}`;
      const pulseRes = await pull(pulseUrl);
      if (pulseRes.status === 401) {
        router.replace("/login");
        return;
      }
      const pulseTag = pulseRes.headers.get("ETag");
      if (pulseTag) etagRef.current[pulseUrl] = pulseTag;
      if (pulseRes.status === 304 && eventsBootstrapped) {
        const pullExtra = (url: string) => {
          const headers: Record<string, string> = {};
          const tag = etagRef.current[url];
          if (tag) headers["If-None-Match"] = tag;
          return fetch(url, { headers });
        };
        if (tab === "sectors" && !etagRef.current["/api/us-sectors"]) {
          const sRes = await pullExtra("/api/us-sectors");
          if (sRes.status === 401) {
            router.replace("/login");
            return;
          }
          const sTag = sRes.headers.get("ETag");
          if (sTag) etagRef.current["/api/us-sectors"] = sTag;
          if (sRes.status !== 304 && sRes.ok) {
            const body = (await sRes.json()) as SectorWorkbook & { sectors?: SectorTile[]; data_warning?: string };
            setSectors(Array.isArray(body.sectors) ? body.sectors : []);
            setSectorWarn(warningLabel(body.data_warning || ""));
            setSectorBook({
              summary: body.summary,
              config_weights: body.config_weights,
              how_to_use: body.how_to_use,
              source_file: body.source_file,
              mapping_loaded: body.mapping_loaded,
              updated_at: body.updated_at,
            });
          }
        } else if (tab === "signals" && !etagRef.current["/api/signal-analytics"]) {
          const gRes = await pullExtra("/api/signal-analytics");
          if (gRes.status === 401) {
            router.replace("/login");
            return;
          }
          const gTag = gRes.headers.get("ETag");
          if (gTag) etagRef.current["/api/signal-analytics"] = gTag;
          if (gRes.status !== 304 && gRes.ok) {
            const body = (await gRes.json()) as { tags?: SignalTagRow[]; data_warning?: string };
            setSignalTags(Array.isArray(body.tags) ? body.tags : []);
            setSignalWarn(warningLabel(body.data_warning || ""));
          }
        } else if (tab === "quant" && !etagRef.current["/api/quant-lab"]) {
          const qRes = await pullExtra("/api/quant-lab");
          if (qRes.status === 401) {
            router.replace("/login");
            return;
          }
          const qTag = qRes.headers.get("ETag");
          if (qTag) etagRef.current["/api/quant-lab"] = qTag;
          if (qRes.status !== 304 && qRes.ok) {
            const body = (await qRes.json()) as QuantLabPayload & { data_warning?: string };
            setQuantLab(body);
            setQuantWarn(warningLabel(body.data_warning || ""));
          }
        } else if (tab === "control") {
          const cRes = await pullExtra("/api/control");
          if (cRes.status === 401) {
            router.replace("/login");
            return;
          }
          const cTag = cRes.headers.get("ETag");
          if (cTag) etagRef.current["/api/control"] = cTag;
          if (cRes.status !== 304 && cRes.ok) {
            const body = (await cRes.json()) as { commands?: ControlCommandRow[]; data_warning?: string };
            setCommands(Array.isArray(body.commands) ? body.commands : []);
            setControlWarn(warningLabel(body.data_warning || ""));
          }
        }
        setError("");
        setLastFetchMs(Date.now());
        return;
      }
      const pulse = pulseRes.ok ? ((await pulseRes.json()) as Record<string, string>) : {};
      const unchanged = (key: string, url: string) =>
        Boolean(eventsBootstrapped && pulse[key] && etagRef.current[url] === `"${pulse[key]}"`);
      const [oRes, pRes, eRes, aRes, rRes] = await Promise.all([
        unchanged("overview", overviewUrl) ? Promise.resolve(null) : pull(overviewUrl),
        unchanged("positions", positionsUrl) ? Promise.resolve(null) : pull(positionsUrl),
        unchanged("events", eventsUrl) ? Promise.resolve(null) : pull(eventsUrl),
        unchanged("analytics", analyticsUrl) ? Promise.resolve(null) : pull(analyticsUrl),
        unchanged("review", reviewUrl) ? Promise.resolve(null) : pull(reviewUrl),
      ]);
      if ([oRes, pRes, eRes, aRes, rRes].some((r) => r?.status === 401)) {
        router.replace("/login");
        return;
      }
      const remember = (url: string, res: Response) => {
        const tag = res.headers.get("ETag");
        if (tag) etagRef.current[url] = tag;
      };
      if (oRes) remember(overviewUrl, oRes);
      if (pRes) remember(positionsUrl, pRes);
      if (eRes) remember(eventsUrl, eRes);
      if (aRes) remember(analyticsUrl, aRes);
      if (rRes) remember(reviewUrl, rRes);
      if (oRes && oRes.status !== 304) setOverview((await oRes.json()) as Overview);
      if (pRes && pRes.status !== 304) {
        const p = (await pRes.json()) as { positions?: Position[]; data_warning?: string };
        setPositions(Array.isArray(p.positions) ? p.positions : []);
        setPosWarn(warningLabel(p.data_warning || ""));
      }
      let nextEvents: EventRow[] | null = null;
      if (eRes && eRes.status !== 304) {
        const e = (await eRes.json()) as { events?: EventRow[]; data_warning?: string };
        nextEvents = Array.isArray(e.events) ? e.events : [];
        setEventsWarn(e.data_warning && e.data_warning !== "empty" ? warningLabel(e.data_warning) : "");
      }
      if (nextEvents) {
        if (eventsBootstrapped && seenEventKeyRef.current) {
          const newest = nextEvents[0];
          const newestKey = newest ? `${newest.ts}|${newest.category}|${newest.title}` : "";
          if (newestKey && newestKey !== seenEventKeyRef.current) {
            const cat = String(newest?.category || "").toUpperCase();
            if (cat === "BUY" || cat === "SELL" || cat === "STOP") {
              const msg = `${categoryLabel(cat)} · ${plainKorean(newest?.title || "새 기록").slice(0, 48)}`;
              setToast({ id: Date.now(), text: msg, category: cat === "STOP" ? "SELL" : cat });
            }
          }
        }
        if (nextEvents[0]) {
          seenEventKeyRef.current = `${nextEvents[0].ts}|${nextEvents[0].category}|${nextEvents[0].title}`;
        }
        setEvents(nextEvents);
      }
      if (aRes && aRes.status !== 304) setAnalytics((await aRes.json()) as Analytics);
      if (rRes && rRes.status !== 304) setReview((await rRes.json()) as Review);
      if (tab === "sectors" && !unchanged("us_sectors", "/api/us-sectors")) {
        const sRes = await pull("/api/us-sectors");
        if (sRes.status === 401) {
          router.replace("/login");
          return;
        }
        remember("/api/us-sectors", sRes);
        if (sRes.status !== 304 && sRes.ok) {
          const body = (await sRes.json()) as SectorWorkbook & { sectors?: SectorTile[]; data_warning?: string };
          setSectors(Array.isArray(body.sectors) ? body.sectors : []);
          setSectorWarn(warningLabel(body.data_warning || ""));
          setSectorBook({
            summary: body.summary,
            config_weights: body.config_weights,
            how_to_use: body.how_to_use,
            source_file: body.source_file,
            mapping_loaded: body.mapping_loaded,
            updated_at: body.updated_at,
          });
        }
      }
      if (tab === "signals" && !unchanged("signal_tags", "/api/signal-analytics")) {
        const gRes = await pull("/api/signal-analytics");
        if (gRes.status === 401) {
          router.replace("/login");
          return;
        }
        remember("/api/signal-analytics", gRes);
        if (gRes.status !== 304 && gRes.ok) {
          const body = (await gRes.json()) as { tags?: SignalTagRow[]; data_warning?: string };
          setSignalTags(Array.isArray(body.tags) ? body.tags : []);
          setSignalWarn(warningLabel(body.data_warning || ""));
        }
      }
      if (tab === "quant" && !unchanged("quant_lab", "/api/quant-lab")) {
        const qRes = await pull("/api/quant-lab");
        if (qRes.status === 401) {
          router.replace("/login");
          return;
        }
        remember("/api/quant-lab", qRes);
        if (qRes.status !== 304 && qRes.ok) {
          const body = (await qRes.json()) as QuantLabPayload & { data_warning?: string };
          setQuantLab(body);
          setQuantWarn(warningLabel(body.data_warning || ""));
        }
      }
      if (tab === "control") {
        const headers: Record<string, string> = {};
        const tag = etagRef.current["/api/control"];
        if (tag) headers["If-None-Match"] = tag;
        const cRes = await fetch("/api/control", { headers });
        if (cRes.status === 401) {
          router.replace("/login");
          return;
        }
        const cTag = cRes.headers.get("ETag");
        if (cTag) etagRef.current["/api/control"] = cTag;
        if (cRes.status !== 304 && cRes.ok) {
          const body = (await cRes.json()) as { commands?: ControlCommandRow[]; data_warning?: string };
          setCommands(Array.isArray(body.commands) ? body.commands : []);
          setControlWarn(warningLabel(body.data_warning || ""));
        }
      }
      setError("");
      setEventsBootstrapped(true);
      setLastFetchMs(Date.now());
    } catch (err) {
      setError(warningLabel(err instanceof Error ? err.message : "새로고침에 실패했습니다") || "새로고침에 실패했습니다");
    } finally {
      if (showSpinner) setEventsLoading(false);
    }
  }, [category, qDebounced, router, eventsBootstrapped, reviewDays, analyticsDays, tab]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const pollingPausedRef = useRef(pollingPaused);
  pollingPausedRef.current = pollingPaused;

  useEffect(() => {
    const nav = bottomTabsRef.current;
    if (!nav) return;
    const pin = () => {
      const mobile = window.matchMedia("(max-width: 720px)").matches;
      const vv = window.visualViewport;
      if (!mobile || !vv) {
        nav.style.left = "";
        nav.style.width = "";
        nav.style.bottom = "";
        return;
      }
      const bottomGap = Math.max(0, window.innerHeight - vv.height - vv.offsetTop);
      nav.style.left = `${vv.offsetLeft}px`;
      nav.style.width = `${vv.width}px`;
      nav.style.bottom = `${bottomGap}px`;
    };
    pin();
    window.visualViewport?.addEventListener("resize", pin);
    window.visualViewport?.addEventListener("scroll", pin);
    window.addEventListener("resize", pin);
    return () => {
      window.visualViewport?.removeEventListener("resize", pin);
      window.visualViewport?.removeEventListener("scroll", pin);
      window.removeEventListener("resize", pin);
    };
  }, []);

  useEffect(() => {
    const onVisibility = () => {
      const hidden = document.visibilityState === "hidden";
      setPageHidden(hidden);
      if (!hidden && !pollingPausedRef.current) void refresh();
    };
    setPageHidden(document.visibilityState === "hidden");
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, [refresh]);

  useEffect(() => {
    if (pollingPaused || pageHidden) return;
    const id = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(id);
  }, [refresh, pollingPaused, pageHidden]);

  useEffect(() => {
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    const id = window.setTimeout(() => setQDebounced(q), 300);
    return () => window.clearTimeout(id);
  }, [q]);

  useEffect(() => {
    if (!briefingOpen) return;
    function onKey(e: { key: string }) {
      if (e.key === "Escape") setBriefingOpen(false);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [briefingOpen]);

  useEffect(() => {
    const ls = loadPrefs();
    const url = prefsFromUrl(window.location.search);
    const merged: DashPrefs = { ...defaultPrefs(), ...ls, ...url };
    setTab(merged.tab);
    setReviewDays(merged.reviewDays);
    setAnalyticsDays(merged.analyticsDays);
    setCategory(merged.category);
    setPollingPaused(merged.pollingPaused);
    setFeedDensity(merged.feedDensity);
    setFeedTimeMode(merged.feedTimeMode);
    setHydrated(true);
  }, []);

  useEffect(() => {
    if (!hydrated) return;
    const prefs: DashPrefs = {
      tab,
      reviewDays,
      analyticsDays,
      category,
      pollingPaused,
      feedDensity,
      feedTimeMode,
    };
    savePrefs(prefs);
    writePrefsToUrl(prefs);
  }, [hydrated, tab, reviewDays, analyticsDays, category, pollingPaused, feedDensity, feedTimeMode]);

  useEffect(() => {
    function onScroll() {
      const y = window.scrollY || 0;
      setStickyElevated(y > 8);
      setShowScrollTop(tab === "overview" && y > 420);
    }
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, [tab]);

  useEffect(() => {
    if (!hydrated) return;
    function onKey(e: KeyboardEvent) {
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
      if (e.key === "1") setTab("overview");
      else if (e.key === "2") setTab("review");
      else if (e.key === "3") setTab("analytics");
      else if (e.key === "4") setTab("sectors");
      else if (e.key === "5") setTab("signals");
      else if (e.key === "6") setTab("control");
      else if (e.key === "r" || e.key === "R") {
        e.preventDefault();
        void refresh();
      } else if (e.key === "p" || e.key === "P") {
        e.preventDefault();
        setPollingPaused((v) => !v);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [hydrated, refresh]);

  useEffect(() => {
    if (!toast) return;
    const id = window.setTimeout(() => setToast(null), 4500);
    return () => window.clearTimeout(id);
  }, [toast]);

  const botLabel = botStatusLabel(overview.bot?.active);
  const mem = overview.memory || {};
  const relativeAsOf = formatRelativeAsOf(overview.as_of, nowMs);
  const asOfTitle = overview.as_of || "";
  const reviewRelative = formatRelativeAsOf(review.as_of, nowMs);
  const scheduleEvents = useMemo(
    () => events.filter((ev) => String(ev.category || "").toUpperCase() === "SCHEDULE").slice(0, 8),
    [events],
  );
  const healthWarn =
    [overview.data_warning, review.data_warning, posWarn, eventsWarn, error]
    .map((w) => warningLabel(String(w || "").trim()))
    .filter(Boolean)[0] || "";
  const botOk = botIsOk(overview.bot?.active);

  const latestCum = useMemo(() => {
    const rows = analytics.daily_pnl || [];
    return rows.length ? rows[rows.length - 1].cum_pnl : null;
  }, [analytics.daily_pnl]);

  const pnlBarMax = useMemo(() => {
    const rows = analytics.daily_pnl || [];
    const m = Math.max(0, ...rows.map((r) => Math.abs(Number(r.pnl) || 0)));
    return m || 1;
  }, [analytics.daily_pnl]);

  const positionStatuses = useMemo(() => {
    const set = new Set<string>();
    for (const p of positions) {
      const s = String(p.status || "").trim();
      if (s) set.add(s);
    }
    return Array.from(set).sort((a, b) => positionStatusLabel(a).localeCompare(positionStatusLabel(b), "ko"));
  }, [positions]);

  const visiblePositions = useMemo(() => {
    let rows = positions.slice();
    const nameQ = posNameQ.trim().toLowerCase();
    if (nameQ) {
      rows = rows.filter((p) => String(p.name || "").toLowerCase().includes(nameQ));
    }
    if (posStatus) {
      rows = rows.filter((p) => String(p.status || "") === posStatus);
    }
    if (posSort === "pnl_asc" || posSort === "pnl_desc") {
      const dir = posSort === "pnl_asc" ? 1 : -1;
      rows.sort((a, b) => {
        const av = a.pnl_pct;
        const bv = b.pnl_pct;
        if (av == null && bv == null) return 0;
        if (av == null) return 1;
        if (bv == null) return -1;
        return (av - bv) * dir;
      });
    }
    return rows.slice(0, 40);
  }, [positions, posSort, posStatus, posNameQ]);

  const winRatePct = useMemo(() => {
    const wr = analytics.win_rate;
    if (wr == null || Number.isNaN(Number(wr))) return null;
    return Math.max(0, Math.min(100, Number(wr)));
  }, [analytics.win_rate]);

  const buy = review.buy || {};
  const sell = review.sell || {};
  const deferred = review.deferred || {};
  const reviewTotal =
    Number(buy.total || 0) + Number(sell.total || 0) + Number(deferred.total || 0);

  const buyStatuses = useMemo(
    () => uniqueStatuses(buy.records || [], BUY_STATUS),
    [buy.records],
  );
  const sellStatuses = useMemo(
    () => uniqueStatuses(sell.records || [], SELL_STATUS),
    [sell.records],
  );
  const deferStatuses = useMemo(
    () => uniqueStatuses(deferred.records || [], DEFER_STATUS),
    [deferred.records],
  );

  const buyRows = useMemo(
    () => filterByStatus(buy.records || [], buyStatusesSel),
    [buy.records, buyStatusesSel],
  );
  const sellRows = useMemo(
    () => filterByStatus(sell.records || [], sellStatusesSel),
    [sell.records, sellStatusesSel],
  );
  const deferRows = useMemo(
    () => filterByStatus(deferred.records || [], deferStatusesSel),
    [deferred.records, deferStatusesSel],
  );

  const pollSecsLeft = pollingPaused
    ? null
    : Math.max(0, Math.ceil((POLL_MS - (nowMs - lastFetchMs)) / 1000));

  const guardMax = useMemo(() => {
    const rows = analytics.guard_reasons || [];
    return Math.max(1, ...rows.map((g) => Number(g.count) || 0));
  }, [analytics.guard_reasons]);

  function onTabKeyDown(e: ReactKeyboardEvent<HTMLDivElement>) {
    const idx = TABS.findIndex((t) => t.id === tab);
    if (idx < 0) return;
    let next = idx;
    if (e.key === "ArrowRight" || e.key === "ArrowDown") next = (idx + 1) % TABS.length;
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = (idx - 1 + TABS.length) % TABS.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = TABS.length - 1;
    else return;
    e.preventDefault();
    setTab(TABS[next].id);
    const el = document.getElementById(`dash-tab-${TABS[next].id}`);
    el?.focus();
  }

  async function logout() {
    await fetch("/api/admin/logout", { method: "POST" });
    router.replace("/login");
  }

  function downloadPositionsCsv() {
    const header = ["종목명", "손익률", "구간", "상태"];
    const lines = [header.join(",")];
    for (const row of visiblePositions) {
      const name = String(row.name || "").replaceAll('"', '""');
      const pnl = row.pnl_pct == null ? "" : Number(row.pnl_pct).toFixed(2);
      const stage = stageLabel(row.stage).replaceAll('"', '""');
      const status = positionStatusLabel(row.status).replaceAll('"', '""');
      lines.push(`"${name}",${pnl},"${stage}","${status}"`);
    }
    const csv = lines.join("\n");
    if (/\b\d{6}\b/.test(csv)) {
      setCopyMsg("표 저장 차단: 종목코드 감지");
      setTimeout(() => setCopyMsg(""), 2500);
      return;
    }
    const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "보유종목.csv";
    a.click();
    URL.revokeObjectURL(url);
  }

  function expandAllFeedBodies(expand: boolean) {
    const next: Record<string, boolean> = {};
    events.forEach((ev, i) => {
      next[`${ev.ts}-${i}`] = expand;
    });
    setExpandedBodies(next);
  }

  async function copyShareUrl() {
    try {
      await navigator.clipboard.writeText(window.location.href);
      setCopyMsg("주소 복사됨");
    } catch {
      setCopyMsg("주소 복사 실패");
    }
    setTimeout(() => setCopyMsg(""), 2000);
  }

  async function copyFeedEvent(ev: EventRow) {
    const text = [`[${categoryLabel(ev.category)}] ${plainKorean(ev.title) || "(제목 없음)"}`, plainKorean(ev.body || "")]
      .filter(Boolean)
      .join("\n")
      .trim();
    if (!text) {
      setCopyMsg("복사할 내용 없음");
      setTimeout(() => setCopyMsg(""), 2000);
      return;
    }
    if (/\b\d{6}\b/.test(text)) {
      setCopyMsg("복사 차단: 종목코드 감지");
      setTimeout(() => setCopyMsg(""), 2500);
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      setCopyMsg("기록 복사됨");
    } catch {
      setCopyMsg("복사 실패");
    }
    setTimeout(() => setCopyMsg(""), 2000);
  }

  function jumpToEvents(cat: string) {
    setTab("overview");
    setCategory(cat);
    setQ("");
  }

  function jumpToReview() {
    setTab("review");
  }

  async function copyReviewSummary() {
    const text = plainKorean((review.summary_lines || []).join("\n")).trim();
    if (!text) {
      setCopyMsg("복사할 요약 없음");
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      setCopyMsg("요약 복사됨");
    } catch {
      setCopyMsg("복사 실패");
    }
    setTimeout(() => setCopyMsg(""), 2000);
  }

  function downloadReviewJson() {
    const payload = {
      days: review.days ?? reviewDays,
      as_of: review.as_of || "",
      summary_lines: review.summary_lines || [],
      buy: { ...buy, records: buy.records || [] },
      sell: { ...sell, records: sell.records || [] },
      deferred: { ...deferred, records: deferred.records || [] },
    };
    const blob = JSON.stringify(payload, null, 2);
    if (/\b\d{6}\b/.test(blob)) {
      setCopyMsg("파일 받기 차단: 종목코드 감지");
      setTimeout(() => setCopyMsg(""), 2500);
      return;
    }
    const url = URL.createObjectURL(new Blob([blob], { type: "application/json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `복기-${review.days ?? reviewDays}일.json`;
    a.click();
    URL.revokeObjectURL(url);
    setCopyMsg("기록 파일 받음");
    setTimeout(() => setCopyMsg(""), 2000);
  }

  return (
    <div className="shell density-rhythm">
      <div className={`dash-sticky ${stickyElevated ? "is-elevated" : ""}`}>
        <header className="dash-header">
          <div className="dash-brand">
            <strong className="brand-mark">주식 대시보드</strong>
            <span className="pill version-pill" title="대시보드 화면 버전">
              {dashboardVersionLabel()}
            </span>
            <span className="pill">{botLabel}</span>
            <span className="pill tabular hide-mobile">
              남은 메모리 {mem.mem_available_mb ?? "-"}/{mem.mem_total_mb ?? "-"}
            </span>
          </div>
          <div className="dash-actions">
            <span className="pill as-of-pill" title={asOfTitle}>
              <span className={`live-dot ${pollingPaused ? "paused" : ""}`} aria-hidden />
              갱신 <span className="tabular">{relativeAsOf}</span>
            </span>
            <span className="pill hide-mobile">
              {pollingPaused
                ? "갱신 멈춤"
                : `다음 갱신 ${pollSecsLeft ?? "-"}초`}
            </span>
            {copyMsg ? <span className="muted hide-mobile">{copyMsg}</span> : null}
            <button className="btn" type="button" onClick={() => void copyShareUrl()}>
              주소 복사
            </button>
            <button
              className="btn"
              type="button"
              aria-pressed={pollingPaused}
              onClick={() => setPollingPaused((p) => !p)}
            >
              {pollingPaused ? "재개" : "일시정지"}
            </button>
            <button className="btn" type="button" onClick={() => void refresh()}>
              새로고침
            </button>
            <button className="btn" type="button" onClick={() => void logout()}>
              로그아웃
            </button>
          </div>
        </header>

        <div
          className="tab-bar desktop-tabs"
          role="tablist"
          aria-label="대시보드 섹션"
          onKeyDown={onTabKeyDown}
        >
          {TABS.map((t) => (
            <button
              key={t.id}
              id={`dash-tab-${t.id}`}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              aria-controls={`dash-panel-${t.id}`}
              tabIndex={tab === t.id ? 0 : -1}
              className={`tab-btn ${tab === t.id ? "active" : ""}`}
              onClick={() => setTab(t.id)}
            >
              {t.label}
              {t.id === "review" && reviewTotal > 0 ? (
                <span className="tab-count">{reviewTotal}</span>
              ) : null}
            </button>
          ))}
        </div>
      </div>

      <div className="health-strip" role="status" aria-live="polite">
        <span className={botOk ? "health-ok" : "health-warn"}>봇 {botLabel}</span>
        <span className="muted">·</span>
        <span title={asOfTitle}>개요 {relativeAsOf}</span>
        <span className="muted">·</span>
        <span title={review.as_of || ""}>복기 {reviewRelative}</span>
        {healthWarn ? (
          <>
            <span className="muted">·</span>
            <span className="health-bad">{healthWarn.slice(0, 80)}</span>
          </>
        ) : (
          <>
            <span className="muted">·</span>
            <span className="health-ok">경고 없음</span>
          </>
        )}
      </div>

      {error ? <p className="warn">{warningLabel(error)}</p> : null}
      {overview.data_warning ? <p className="warn">{warningLabel(overview.data_warning)}</p> : null}

      <div
        key={tab}
        id={`dash-panel-${tab}`}
        role="tabpanel"
        aria-labelledby={`dash-tab-${tab}`}
        className="tab-panel"
      >
      {tab === "overview" ? (
        <>
          <section className="kpi-grid" style={{ marginBottom: "0.9rem" }}>
            <div className="card kpi-card kpi-primary panel-depth-2">
              <div className="kpi-label">손절 감시</div>
              <div className="kpi-value tabular">{overview.active_stop_count ?? 0}</div>
            </div>
            <button
              type="button"
              className="card kpi-card kpi-buy kpi-clickable"
              onClick={() => jumpToEvents("BUY")}
            >
              <div className="kpi-label">오늘 매수 / 매도</div>
              <div className="kpi-value tabular">
                {overview.buys_today ?? 0}
                <span className="kpi-secondary"> / {overview.sells_today ?? 0}</span>
              </div>
            </button>
            <button
              type="button"
              className="card kpi-card kpi-warn kpi-clickable"
              onClick={() => jumpToEvents("SELL")}
            >
              <div className="kpi-label">가드 차단·건너뜀</div>
              <div className="kpi-value tabular">{overview.guard_blocks_today ?? 0}</div>
            </button>
            <button
              type="button"
              className="card kpi-card kpi-clickable"
              onClick={() => setBriefingOpen(true)}
            >
              <div className="kpi-label">최근 브리핑</div>
              <div className="kpi-brief">{plainKorean(overview.latest_briefing) || "-"}</div>
            </button>
          </section>

          <section className="grid-2" style={{ marginBottom: "0.9rem" }}>
            <div className={`card feed-card feed-density-${feedDensity}`}>
              <div className="panel-tools sticky-filters">
                {CATS.map((c) => (
                  <button
                    key={c.id || "all"}
                    type="button"
                    className="btn"
                    style={{
                      background: category === c.id ? "var(--accent)" : undefined,
                      borderColor: category === c.id ? "transparent" : undefined,
                    }}
                    onClick={() => setCategory(c.id)}
                  >
                    {c.label}
                  </button>
                ))}
                <input
                  className="search-input"
                  placeholder="종목명 검색"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                />
                <button
                  type="button"
                  className="btn"
                  onClick={() =>
                    setFeedDensity((d) => (d === "compact" ? "comfortable" : "compact"))
                  }
                >
                  {feedDensity === "compact" ? "여유" : "밀집"}
                </button>
                <button
                  type="button"
                  className="btn"
                  aria-pressed={feedTimeMode === "relative"}
                  onClick={() =>
                    setFeedTimeMode((m) => (m === "relative" ? "absolute" : "relative"))
                  }
                >
                  {feedTimeMode === "relative" ? "절대시각" : "상대시각"}
                </button>
                <button type="button" className="btn" onClick={() => expandAllFeedBodies(true)}>
                  전체 펼침
                </button>
                <button type="button" className="btn" onClick={() => expandAllFeedBodies(false)}>
                  전체 접기
                </button>
              </div>
              <div className="feed" aria-busy={eventsLoading}>
                {eventsLoading && events.length === 0 ? (
                  <div className="skeleton-stack" aria-hidden>
                    <div className="skeleton-line" />
                    <div className="skeleton-line short" />
                    <div className="skeleton-line" />
                    <div className="skeleton-line short" />
                  </div>
                ) : events.length === 0 ? (
                  <div className="feed-empty">
                    <p style={{ margin: "0 0 0.35rem", fontWeight: 600 }}>표시할 기록 없음</p>
                    <p className="muted" style={{ margin: 0 }}>
                      {category || q
                        ? "필터·검색 조건을 넓혀 보세요."
                        : "매매 기록이 올라오면 여기에 보입니다."}
                    </p>
                    {(category || q) && (
                      <button
                        type="button"
                        className="btn"
                        style={{ marginTop: "0.65rem" }}
                        onClick={() => {
                          setCategory("");
                          setQ("");
                        }}
                      >
                        필터 초기화
                      </button>
                    )}
                    {eventsWarn ? <p className="warn">{warningLabel(eventsWarn)}</p> : null}
                  </div>
                ) : (
                  events.map((ev, i) => {
                    const key = `${ev.ts}-${i}`;
                    const expanded = !!expandedBodies[key];
                    const body = (ev.body || "").slice(0, 800);
                    const long = body.length > 120 || body.split("\n").length > 2;
                    return (
                      <div key={key} className={`feed-item feed-enter ${ev.category || ""}`}>
                        <div className="muted tabular" style={{ display: "flex", gap: "0.45rem", alignItems: "center" }}>
                          <span title={ev.ts || ""}>{formatFeedTs(ev.ts, feedTimeMode, nowMs)}</span>
                          <span className={catBadgeClass(ev.category)}>{categoryLabel(ev.category)}</span>
                        </div>
                        <div style={{ fontWeight: 600 }}>{plainKorean(ev.title) || "(제목 없음)"}</div>
                        {body ? (
                          <>
                            <pre
                              className={`feed-body muted ${expanded ? "expanded" : "clamped"}`}
                            >
                              {plainKorean(body)}
                            </pre>
                            <div className="feed-item-actions">
                              {long ? (
                                <button
                                  type="button"
                                  className="btn btn-link"
                                  onClick={() =>
                                    setExpandedBodies((prev) => ({
                                      ...prev,
                                      [key]: !expanded,
                                    }))
                                  }
                                >
                                  {expanded ? "접기" : "더 보기"}
                                </button>
                              ) : null}
                              <button
                                type="button"
                                className="btn btn-link"
                                onClick={() => void copyFeedEvent(ev)}
                              >
                                복사
                              </button>
                            </div>
                          </>
                        ) : (
                          <div className="feed-item-actions">
                            <button
                              type="button"
                              className="btn btn-link"
                              onClick={() => void copyFeedEvent(ev)}
                            >
                              복사
                            </button>
                          </div>
                        )}
                      </div>
                    );
                  })
                )}
              </div>
            </div>

            <div className="card">
              <h2 className="panel-title">감시 종목 · 손절/익절</h2>
              <div className="panel-tools pos-tools">
                <input
                  className="search-input"
                  placeholder="종목명 필터"
                  value={posNameQ}
                  onChange={(e) => setPosNameQ(e.target.value)}
                  aria-label="감시 종목명 필터"
                />
                <button type="button" className="btn" onClick={downloadPositionsCsv}>
                  표 저장
                </button>
                <button
                  type="button"
                  className="btn"
                  style={{
                    background: posSort.startsWith("pnl") ? "var(--accent)" : undefined,
                    borderColor: posSort.startsWith("pnl") ? "transparent" : undefined,
                  }}
                  onClick={() =>
                    setPosSort((s) =>
                      s === "pnl_asc" ? "pnl_desc" : s === "pnl_desc" ? "default" : "pnl_asc",
                    )
                  }
                >
                  손익{" "}
                  {posSort === "pnl_asc" ? "↑손실" : posSort === "pnl_desc" ? "↓수익" : "정렬"}
                </button>
                <button
                  type="button"
                  className="btn"
                  style={{
                    background: posStatus === "" ? "var(--accent)" : undefined,
                    borderColor: posStatus === "" ? "transparent" : undefined,
                  }}
                  onClick={() => setPosStatus("")}
                >
                  전체
                </button>
                {positionStatuses.map((st) => (
                  <button
                    key={st}
                    type="button"
                    className="btn"
                    style={{
                      background: posStatus === st ? "var(--accent)" : undefined,
                      borderColor: posStatus === st ? "transparent" : undefined,
                    }}
                    onClick={() => setPosStatus(st)}
                  >
                    {positionStatusLabel(st)}
                  </button>
                ))}
              </div>
              <div className="table-scroll">
              <table className="table-dense table-hairlines">
                <thead>
                  <tr>
                    <th>종목명</th>
                    <th>손익률</th>
                    <th>구간</th>
                  </tr>
                </thead>
                <tbody>
                  {visiblePositions.length === 0 ? (
                    <tr>
                      <td colSpan={3} className="muted">
                        {positions.length === 0
                          ? "감시 종목 없음"
                          : "조건에 맞는 감시 종목 없음"}
                      </td>
                    </tr>
                  ) : (
                    visiblePositions.map((p, i) => {
                      const pnl = p.pnl_pct;
                      const cls = pnl == null ? "" : pnl >= 0 ? "up" : "down";
                      return (
                        <tr key={`${p.name}-${i}`} className={pnlHeatClass(pnl)}>
                          <td>{p.name || "-"}</td>
                          <td className={`tabular ${cls}`}>
                            {pnl == null ? "-" : `${pnl.toFixed(2)}%`}
                          </td>
                          <td>
                            <span className="stage-badge">{stageLabel(p.stage)}</span>{" "}
                            <span className="status-chip">{positionStatusLabel(p.status)}</span>
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
              </div>
              {posWarn ? <p className="warn">{warningLabel(posWarn)}</p> : null}
            </div>
          </section>
        </>
      ) : null}

      {tab === "review" ? (
        <section className="review-stack">
          <div className="review-intro card">
            <div className="review-intro-head">
              <div>
                <h2 className="panel-title">
                  매수·매도 복기 ({review.days ?? reviewDays}일)
                </h2>
                <p className="muted" style={{ margin: "0.25rem 0 0" }}>
                  추격정정 · 미체결 재주문 · 유예매도 판정을 한 화면에서 사후 검증합니다.
                </p>
              </div>
              <div className="panel-tools review-days" role="group" aria-label="복기 기간">
                {REVIEW_DAYS.map((d) => (
                  <button
                    key={d}
                    type="button"
                    className={`btn ${reviewDays === d ? "btn-active" : ""}`}
                    aria-pressed={reviewDays === d}
                    onClick={() => {
                      setReviewDays(d);
                      setBuyStatusesSel([]);
                      setSellStatusesSel([]);
                      setDeferStatusesSel([]);
                    }}
                  >
                    {d}일
                  </button>
                ))}
              </div>
            </div>
            {review.data_warning ? <p className="warn">{warningLabel(review.data_warning)}</p> : null}
          </div>

          <div className="kpi-grid review-kpis">
            <button type="button" className="card kpi-card kpi-buy kpi-clickable" onClick={jumpToReview}>
              <div className="kpi-label">매수 추격</div>
              <div className="kpi-value tabular">{buy.total ?? 0}</div>
              <div className="muted review-sub">
                정정 {buy.amended ?? 0} · 가드취소 {buy.cancelled ?? 0} · 체결 {buy.filled ?? 0}
              </div>
            </button>
            <button type="button" className="card kpi-card kpi-sell kpi-clickable" onClick={jumpToReview}>
              <div className="kpi-label">매도 재주문</div>
              <div className="kpi-value tabular">{sell.total ?? 0}</div>
              <div className="muted review-sub">
                재주문 {sell.reordered ?? 0} · 실패 {sell.reorder_failed ?? 0} · 체결{" "}
                {sell.filled ?? 0}
              </div>
            </button>
            <div className="card kpi-card kpi-warn">
              <div className="kpi-label">유예매도</div>
              <div className="kpi-value tabular">{deferred.total ?? 0}</div>
              <div className="muted review-sub">
                긴급 {deferred.escalated_sell ?? 0} · 반등취소{" "}
                {deferred.invalidated_rebound ?? 0} · 한도보류 {deferred.budget_deferred ?? 0}
              </div>
            </div>
            <div className="card kpi-card kpi-primary">
              <div className="kpi-label">추격 평균</div>
              <div className="kpi-value kpi-secondary tabular">
                {buy.avg_chase_pct == null ? "-" : `${Number(buy.avg_chase_pct).toFixed(2)}%`}
              </div>
              <div className="muted review-sub">
                평균 손익비 {buy.avg_rr == null ? "-" : Number(buy.avg_rr).toFixed(2)}
              </div>
            </div>
          </div>

          <div className="card panel-depth-2">
            <div className="review-intro-head">
              <h2 className="panel-title">브리핑 요약 · 내보내기</h2>
              <div className="panel-tools review-days">
                <button className="btn" type="button" onClick={() => void copyReviewSummary()}>
                  요약 복사
                </button>
                <button className="btn" type="button" onClick={downloadReviewJson}>
                  기록 파일 받기
                </button>
                {copyMsg ? <span className="muted">{copyMsg}</span> : null}
              </div>
            </div>
            {(review.summary_lines || []).length > 0 ? (
              <pre className="summary-block">{plainKorean((review.summary_lines || []).join("\n"))}</pre>
            ) : (
              <p className="muted">요약 라인 없음</p>
            )}
          </div>

          <div className="grid-2">
            <div className="card">
              <h2 className="panel-title">매수 추격 판정</h2>
              <StatusFilterChips
                statuses={buyStatuses}
                value={buyStatusesSel}
                onChange={setBuyStatusesSel}
                labelMap={BUY_STATUS}
              />
              {(buy.cancelled ?? 0) > 0 ? (
                <p className="muted review-sub">
                  가드취소 상세: 손익비 {buy.cancelled_rr ?? 0} · 시세 지연 {buy.cancelled_stale ?? 0} ·
                  평균가 이탈 {buy.cancelled_vwap ?? 0} · 변동성완화 {buy.cancelled_safety ?? 0}
                </p>
              ) : null}
              <ReviewTable
                rows={buyRows}
                empty={
                  (buy.records || []).length === 0
                    ? "매수 후속기록 없음"
                    : "필터에 맞는 매수 판정 없음"
                }
                statusMap={BUY_STATUS}
                extra={(r) =>
                  r.chase_pct == null
                    ? r.detail || ""
                    : `추격 ${Number(r.chase_pct).toFixed(2)}%${
                        r.effective_rr != null ? ` · 손익비 ${Number(r.effective_rr).toFixed(2)}` : ""
                      }`
                }
              />
            </div>
            <div className="card">
              <h2 className="panel-title">매도 재주문 판정</h2>
              <StatusFilterChips
                statuses={sellStatuses}
                value={sellStatusesSel}
                onChange={setSellStatusesSel}
                labelMap={SELL_STATUS}
              />
              <ReviewTable
                rows={sellRows}
                empty={
                  (sell.records || []).length === 0
                    ? "매도 후속기록 없음"
                    : "필터에 맞는 매도 판정 없음"
                }
                statusMap={SELL_STATUS}
                extra={(r) =>
                  [r.qty ? `${r.qty}주` : "", r.steps ? `${r.steps}회` : "", r.detail || ""]
                    .filter(Boolean)
                    .join(" · ")
                }
              />
            </div>
          </div>

          <div className="card">
            <h2 className="panel-title">유예매도 판정</h2>
            <p className="muted review-sub">
              「매도한도 초과 보류」는 예수금 부족이 아니라, 한 회차 매도비중 상한을 넘겨 미룬
              것입니다.
            </p>
            <StatusFilterChips
              statuses={deferStatuses}
              value={deferStatusesSel}
              onChange={setDeferStatusesSel}
              labelMap={DEFER_STATUS}
            />
            <ReviewTable
              rows={deferRows}
              empty={
                (deferred.records || []).length === 0
                  ? "유예매도 이벤트 없음"
                  : "필터에 맞는 유예매도 없음"
              }
              statusMap={DEFER_STATUS}
              extra={(r) => {
                const bits: string[] = [];
                if (r.close_vs_plan_pct != null) {
                  bits.push(
                    `계획가 대비 ${Number(r.close_vs_plan_pct) >= 0 ? "+" : ""}${Number(
                      r.close_vs_plan_pct,
                    ).toFixed(2)}%`,
                  );
                }
                if (r.budget_blocked_krw != null && Number(r.budget_blocked_krw) > 0) {
                  bits.push(`보류금액 약 ${Number(r.budget_blocked_krw).toLocaleString("ko-KR")}원`);
                }
                if (r.priority) bits.push(`우선순위 ${deferPriorityLabel(r.priority)}`);
                if (r.reason) bits.push(`유형 ${deferReasonLabel(r.reason)}`);
                if (r.detail) bits.push(plainKorean(String(r.detail)));
                return bits.join(" · ") || "사유 없음";
              }}
            />
          </div>
        </section>
      ) : null}

      {tab === "analytics" ? (
        <section className="section-stack">
          <div className="card panel-depth-2">
            <div className="review-intro-head">
              <div style={{ display: "flex", gap: "0.85rem", alignItems: "center" }}>
                <div
                  className="win-rate-ring"
                  style={
                    { "--wr": winRatePct == null ? 0 : winRatePct } as CSSProperties
                  }
                  aria-label={
                    winRatePct == null ? "승률 없음" : `승률 ${winRatePct.toFixed(1)}%`
                  }
                >
                  <div className="win-rate-ring-inner tabular">
                    {winRatePct == null ? "-" : `${winRatePct.toFixed(0)}%`}
                  </div>
                </div>
                <div>
                  <h2 className="panel-title">분석 요약 ({analytics.days ?? analyticsDays}일)</h2>
                  <p className="muted tabular" style={{ margin: "0.25rem 0 0" }}>
                    완료 매매 {analytics.n_trips ?? 0} · 승률{" "}
                    {winRatePct == null ? "-" : `${winRatePct.toFixed(1)}%`} · 누적{" "}
                    {latestCum == null ? "-" : latestCum.toLocaleString()}
                  </p>
                </div>
              </div>
              <div className="panel-tools review-days" role="group" aria-label="분석 기간">
                {ANALYTICS_DAYS.map((d) => (
                  <button
                    key={d}
                    type="button"
                    className={`btn ${analyticsDays === d ? "btn-active" : ""}`}
                    aria-pressed={analyticsDays === d}
                    onClick={() => setAnalyticsDays(normalizeAnalyticsDays(d))}
                  >
                    {d}일
                  </button>
                ))}
              </div>
            </div>
            <div className="pnl-bars" aria-label="일별 손익">
              {(analytics.daily_pnl || []).slice(-14).map((d) => {
                const h = Math.max(6, Math.round((Math.abs(d.pnl) / pnlBarMax) * 64));
                const up = d.pnl >= 0;
                return (
                  <div key={d.date} className="pnl-bar-col" title={`${d.date}: ${d.pnl.toLocaleString()}`}>
                    <div
                      className={`pnl-bar ${up ? "up" : "down"}`}
                      style={{ height: `${h}px` }}
                    />
                    <span className="pnl-bar-label">{d.date.slice(5)}</span>
                  </div>
                );
              })}
            </div>
            {analytics.data_warning ? <p className="warn">{warningLabel(analytics.data_warning)}</p> : null}
          </div>
          <div className="grid-2">
            <div className="card">
              <h2 className="panel-title">일별 손익</h2>
              {(analytics.daily_pnl || []).length === 0 ? (
                <div className="empty-state">
                  <p style={{ margin: "0 0 0.35rem", fontWeight: 600 }}>일별 손익 없음</p>
                  <p className="muted" style={{ margin: 0 }}>기록이 동기화되면 일별 손익이 채워집니다.</p>
                </div>
              ) : (
                <ul className="muted" style={{ margin: "0.5rem 0 0", paddingLeft: "1.1rem" }}>
                  {(analytics.daily_pnl || []).slice(-8).map((d) => (
                    <li key={d.date} className="tabular">
                      {d.date}: {d.pnl.toLocaleString()} (누적 {d.cum_pnl.toLocaleString()})
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div className="card">
              <h2 className="panel-title">청산·가드 사유</h2>
              {(analytics.guard_reasons || []).length === 0 ? (
                <div className="empty-state">
                  <p style={{ margin: "0 0 0.35rem", fontWeight: 600 }}>가드 사유 없음</p>
                  <p className="muted" style={{ margin: 0 }}>
                    기간을 늘리거나 기록이 동기화된 뒤 다시 확인하세요.
                  </p>
                  <button
                    type="button"
                    className="btn"
                    style={{ marginTop: "0.65rem" }}
                    onClick={() => setAnalyticsDays(30)}
                  >
                    30일로 보기
                  </button>
                </div>
              ) : (
                <ul className="reason-bars">
                  {(analytics.guard_reasons || []).slice(0, 10).map((g) => {
                    const pct = Math.max(4, Math.round((Number(g.count) / guardMax) * 100));
                    return (
                      <li key={g.reason}>
                        <div className="reason-bar-meta">
                          <span>{plainKorean(g.reason)}</span>
                          <span className="tabular">{g.count}</span>
                        </div>
                        <div className="reason-bar-track">
                          <div className="reason-bar-fill" style={{ width: `${pct}%` }} />
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          </div>
        </section>
      ) : null}

      {tab === "sectors" ? <UsSectorHeatmap sectors={sectors} warning={sectorWarn} workbook={sectorBook} /> : null}
      {tab === "signals" ? <SignalAnalyticsPanel tags={signalTags} warning={signalWarn} /> : null}
      {tab === "quant" ? (
        <QuantLabPanel data={quantLab} warning={quantWarn} onSent={() => void refresh()} />
      ) : null}
      {tab === "control" ? (
        <ControlTowerPanel commands={commands} warning={controlWarn} onSent={() => void refresh()} />
      ) : null}
      </div>

      <div
        ref={bottomTabsRef}
        className="bottom-tabs"
        role="tablist"
        aria-label="대시보드 섹션 모바일"
        onKeyDown={onTabKeyDown}
      >
        {TABS.map((t) => (
          <button
            key={`m-${t.id}`}
            id={`dash-tab-mobile-${t.id}`}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            tabIndex={tab === t.id ? 0 : -1}
            className={`tab-btn ${tab === t.id ? "active" : ""}`}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>

      {toast ? (
        <button
          type="button"
          className={`event-toast cat-${toast.category}`}
          onClick={() => {
            jumpToEvents(toast.category === "BUY" ? "BUY" : "SELL");
            setToast(null);
          }}
        >
          <span className="event-toast-inner">
            <span className="event-toast-rail" aria-hidden />
            <span className="event-toast-body">{toast.text}</span>
          </span>
          <span className="event-toast-progress" aria-hidden>
            <span key={toast.id} />
          </span>
        </button>
      ) : null}

      {showScrollTop ? (
        <button
          type="button"
          className="scroll-top-fab"
          aria-label="맨 위로"
          onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}
        >
          ↑
        </button>
      ) : null}

      {briefingOpen ? (
        <div
          className="drawer-backdrop"
          role="presentation"
          onClick={() => setBriefingOpen(false)}
        >
          <aside
            className="drawer-panel"
            role="dialog"
            aria-modal="true"
            aria-label="브리핑 상세"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="drawer-head">
              <div>
                <h2 className="panel-title">최근 브리핑</h2>
                <p className="muted" style={{ margin: 0 }}>
                  일정 기록과 함께 확인
                </p>
              </div>
              <button className="btn" type="button" onClick={() => setBriefingOpen(false)}>
                닫기
              </button>
            </div>
            <pre className="summary-block" style={{ marginBottom: "1rem" }}>
              {plainKorean(overview.latest_briefing) || "(브리핑 없음)"}
            </pre>
            <h3 className="panel-title">관련 일정</h3>
            {scheduleEvents.length === 0 ? (
              <p className="muted">일정 기록 없음</p>
            ) : (
              scheduleEvents.map((ev, i) => (
                <div key={`${ev.ts}-${i}`} className="feed-item SCHEDULE" style={{ marginBottom: "0.65rem" }}>
                  <div className="muted tabular">{(ev.ts || "").slice(0, 19)}</div>
                  <div style={{ fontWeight: 600 }}>{plainKorean(ev.title) || "(제목 없음)"}</div>
                  {ev.body ? (
                    <pre className="feed-body muted clamped">{plainKorean(ev.body).slice(0, 400)}</pre>
                  ) : null}
                </div>
              ))
            )}
          </aside>
        </div>
      ) : null}
    </div>
  );
}

function StatusFilterChips({
  statuses,
  value,
  onChange,
  labelMap,
}: {
  statuses: string[];
  value: string[];
  onChange: (next: string[]) => void;
  labelMap: Record<string, string>;
}) {
  if (statuses.length === 0) return null;
  return (
    <div className="panel-tools review-status-chips" role="group" aria-label="판정 상태 필터">
      <button
        type="button"
        className={`btn ${value.length === 0 ? "btn-active" : ""}`}
        aria-pressed={value.length === 0}
        onClick={() => onChange([])}
      >
        전체
      </button>
      {statuses.map((st) => (
        <button
          key={st}
          type="button"
          className={`btn ${value.includes(st) ? "btn-active" : ""}`}
          aria-pressed={value.includes(st)}
          onClick={() => onChange(toggleStatus(value, st))}
        >
          {statusLabel(labelMap, st)}
        </button>
      ))}
    </div>
  );
}

function ReviewTable({
  rows,
  empty,
  statusMap,
  extra,
}: {
  rows: ReviewRecord[];
  empty: string;
  statusMap: Record<string, string>;
  extra: (r: ReviewRecord) => string;
}) {
  const slice = rows.slice(0, 20);
  return (
    <>
      <div className="review-card-list">
        {slice.length === 0 ? (
          <div className="empty-state">
            <p className="muted" style={{ margin: 0 }}>
              {empty}
            </p>
          </div>
        ) : (
          slice.map((r, i) => (
            <article key={`card-${r.at}-${r.name}-${i}`} className="review-card">
              <div className="review-card-top">
                <strong>{r.name || "-"}</strong>
                <span className={`status-chip ${statusTone(r.status)}`}>
                  {plainKorean(r.status_label) || statusLabel(statusMap, r.status)}
                </span>
              </div>
              <div className="muted tabular">{(r.at || r.date || "-").slice(0, 16)}</div>
              {r.reason_detail ? (
                <pre className="summary-block" style={{ marginTop: "0.35rem", whiteSpace: "pre-wrap" }}>
                  {plainKorean(r.reason_detail)}
                </pre>
              ) : (
                <p className="muted" style={{ margin: "0.35rem 0 0" }}>
                  {plainKorean(extra(r)) || "-"}
                </p>
              )}
              {r.next_action ? (
                <p className="muted" style={{ margin: "0.35rem 0 0", color: "var(--accent, #0284c7)" }}>
                  → {plainKorean(r.next_action)}
                </p>
              ) : null}
            </article>
          ))
        )}
      </div>
      <table className="review-desktop-table table-hairlines">
        <thead>
          <tr>
            <th>시각</th>
            <th>종목</th>
            <th>판정</th>
            <th>상세</th>
          </tr>
        </thead>
        <tbody>
          {slice.length === 0 ? (
            <tr>
              <td colSpan={4} className="muted">
                {empty}
              </td>
            </tr>
          ) : (
            slice.map((r, i) => (
              <tr key={`${r.at}-${r.name}-${i}`}>
                <td className="muted tabular">{(r.at || r.date || "-").slice(0, 16)}</td>
                <td>{r.name || "-"}</td>
                <td>
                  <span className={`status-chip ${statusTone(r.status)}`}>
                    {plainKorean(r.status_label) || statusLabel(statusMap, r.status)}
                  </span>
                </td>
                <td className="muted" style={{ whiteSpace: "pre-wrap" }}>
                  {plainKorean(r.reason_detail || extra(r)) || "-"}
                  {r.next_action ? `\n→ ${plainKorean(r.next_action)}` : ""}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </>
  );
}
