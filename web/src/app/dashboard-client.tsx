"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";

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
  daily_pnl?: { date: string; pnl: number; cum_pnl: number }[];
  guard_reasons?: { reason: string; count: number }[];
  win_rate?: number | null;
  total_pnl?: number | null;
  n_trips?: number;
  data_warning?: string;
};

const CATS = [
  { id: "", label: "전체" },
  { id: "BUY", label: "매수" },
  { id: "SELL", label: "매도/손절" },
  { id: "SCHEDULE", label: "스케줄/추천" },
  { id: "DEPLOY", label: "배포/오류" },
];

const POLL_MS = 4000;

export function DashboardClient() {
  const router = useRouter();
  const [overview, setOverview] = useState<Overview>({});
  const [positions, setPositions] = useState<Position[]>([]);
  const [posWarn, setPosWarn] = useState("");
  const [events, setEvents] = useState<EventRow[]>([]);
  const [analytics, setAnalytics] = useState<Analytics>({});
  const [category, setCategory] = useState("");
  const [q, setQ] = useState("");
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [oRes, pRes, eRes, aRes] = await Promise.all([
        fetch("/api/overview"),
        fetch("/api/positions"),
        fetch(`/api/events?limit=80&category=${encodeURIComponent(category)}&q=${encodeURIComponent(q)}`),
        fetch("/api/analytics?days=30"),
      ]);
      if ([oRes, pRes, eRes, aRes].some((r) => r.status === 401)) {
        router.replace("/login");
        return;
      }
      const o = (await oRes.json()) as Overview;
      const p = (await pRes.json()) as { positions?: Position[]; data_warning?: string };
      const e = (await eRes.json()) as { events?: EventRow[] };
      const a = (await aRes.json()) as Analytics;
      setOverview(o);
      setPositions(Array.isArray(p.positions) ? p.positions : []);
      setPosWarn(p.data_warning || "");
      setEvents(Array.isArray(e.events) ? e.events : []);
      setAnalytics(a);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "refresh failed");
    }
  }, [category, q, router]);

  useEffect(() => {
    void refresh();
    const id = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(id);
  }, [refresh]);

  const botLabel = overview.bot?.active || "unknown";
  const mem = overview.memory || {};

  const latestCum = useMemo(() => {
    const rows = analytics.daily_pnl || [];
    return rows.length ? rows[rows.length - 1].cum_pnl : null;
  }, [analytics.daily_pnl]);

  async function logout() {
    await fetch("/api/admin/logout", { method: "POST" });
    router.replace("/login");
  }

  return (
    <div className="shell">
      <header
        style={{
          display: "flex",
          flexWrap: "wrap",
          gap: "0.6rem",
          alignItems: "center",
          justifyContent: "space-between",
          marginBottom: "1rem",
        }}
      >
        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
          <strong style={{ letterSpacing: "-0.02em" }}>ai-stock</strong>
          <span className="pill">{botLabel}</span>
          <span className="pill tabular">
            MEM {mem.mem_available_mb ?? "-"}/{mem.mem_total_mb ?? "-"} MB
          </span>
        </div>
        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
          <span className="muted tabular">{overview.as_of || "-"}</span>
          <span className="pill">polling {POLL_MS / 1000}s</span>
          <button className="btn" type="button" onClick={() => void logout()}>
            로그아웃
          </button>
        </div>
      </header>

      {error ? <p className="warn">{error}</p> : null}
      {overview.data_warning ? <p className="warn">{overview.data_warning}</p> : null}

      <section className="kpi-grid" style={{ marginBottom: "0.9rem" }}>
        <div className="card">
          <div className="muted">스탑 감시</div>
          <div className="tabular" style={{ fontSize: "1.6rem", fontWeight: 600 }}>
            {overview.active_stop_count ?? 0}
          </div>
        </div>
        <div className="card">
          <div className="muted">오늘 매수 / 매도</div>
          <div className="tabular" style={{ fontSize: "1.6rem", fontWeight: 600 }}>
            {overview.buys_today ?? 0} / {overview.sells_today ?? 0}
          </div>
        </div>
        <div className="card">
          <div className="muted">가드 차단·스킵</div>
          <div className="tabular" style={{ fontSize: "1.6rem", fontWeight: 600 }}>
            {overview.guard_blocks_today ?? 0}
          </div>
        </div>
        <div className="card">
          <div className="muted">최근 브리핑</div>
          <div style={{ fontSize: "0.95rem", marginTop: "0.35rem" }}>
            {overview.latest_briefing || "-"}
          </div>
        </div>
      </section>

      <section className="grid-2" style={{ marginBottom: "0.9rem" }}>
        <div className="card">
          <div style={{ display: "flex", flexWrap: "wrap", gap: "0.4rem", marginBottom: "0.7rem" }}>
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
              style={{ width: 160, marginLeft: "auto" }}
              placeholder="종목명 검색"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <div className="feed">
            {events.length === 0 ? (
              <p className="muted">이벤트 없음 (워커 sync 후 표시)</p>
            ) : (
              events.map((ev, i) => (
                <div key={`${ev.ts}-${i}`} className={`feed-item ${ev.category || ""}`}>
                  <div className="muted tabular">
                    {(ev.ts || "").slice(0, 19)} · {ev.category || "-"}
                  </div>
                  <div style={{ fontWeight: 600 }}>{ev.title || "(제목 없음)"}</div>
                  {ev.body ? (
                    <pre
                      className="muted"
                      style={{
                        whiteSpace: "pre-wrap",
                        margin: "0.2rem 0 0",
                        fontFamily: "ui-monospace, Menlo, monospace",
                        fontSize: 12,
                      }}
                    >
                      {ev.body.slice(0, 400)}
                    </pre>
                  ) : null}
                </div>
              ))
            )}
          </div>
        </div>

        <div className="card">
          <h2 style={{ margin: "0 0 0.6rem", fontSize: "0.95rem" }}>감시 포지션 · 손절/익절</h2>
          <table>
            <thead>
              <tr>
                <th>종목명</th>
                <th>PnL%</th>
                <th>구간</th>
              </tr>
            </thead>
            <tbody>
              {positions.length === 0 ? (
                <tr>
                  <td colSpan={3} className="muted">
                    포지션 없음
                  </td>
                </tr>
              ) : (
                positions.slice(0, 40).map((p, i) => {
                  const pnl = p.pnl_pct;
                  const cls =
                    pnl == null ? "" : pnl >= 0 ? "up" : "down";
                  return (
                    <tr key={`${p.name}-${i}`}>
                      <td>{p.name || "-"}</td>
                      <td className={`tabular ${cls}`}>
                        {pnl == null ? "-" : `${pnl.toFixed(2)}%`}
                      </td>
                      <td className="muted">
                        stage {p.stage ?? 0} · {p.status || "-"}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
          {posWarn ? <p className="warn">{posWarn}</p> : null}
        </div>
      </section>

      <section className="grid-2">
        <div className="card">
          <h2 style={{ margin: "0 0 0.5rem", fontSize: "0.95rem" }}>분석 요약 (30일)</h2>
          <p className="muted tabular">
            트립 {analytics.n_trips ?? 0} · 승률{" "}
            {analytics.win_rate == null ? "-" : `${Number(analytics.win_rate).toFixed(1)}%`} · 누적{" "}
            {latestCum == null ? "-" : latestCum.toLocaleString()}
          </p>
          <ul className="muted" style={{ margin: "0.5rem 0 0", paddingLeft: "1.1rem" }}>
            {(analytics.daily_pnl || []).slice(-8).map((d) => (
              <li key={d.date} className="tabular">
                {d.date}: {d.pnl.toLocaleString()} (누적 {d.cum_pnl.toLocaleString()})
              </li>
            ))}
          </ul>
          {analytics.data_warning ? <p className="warn">{analytics.data_warning}</p> : null}
        </div>
        <div className="card">
          <h2 style={{ margin: "0 0 0.5rem", fontSize: "0.95rem" }}>청산·가드 사유</h2>
          <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
            {(analytics.guard_reasons || []).slice(0, 10).map((g) => (
              <li key={g.reason} className="muted">
                {g.reason} · {g.count}
              </li>
            ))}
          </ul>
        </div>
      </section>
    </div>
  );
}
