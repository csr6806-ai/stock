"use client";

export type SignalTagRow = {
  tag?: string;
  type?: string;
  count?: number;
  win_rate_pct?: number | null;
  avg_return_pct?: number | null;
  avg_rr?: number | null;
  ev_pct?: number | null;
};

const TAG_LABELS: Record<string, string> = {
  EVENT_TAILWIND_BUY: "이벤트 순풍 매수",
  US_LAG_CATCHUP: "미국 지연 추격",
  KR_LEADER_DECOUPLING: "국내 주도주 이탈",
  SUPER_RISK_ON: "강한 위험선호",
  US_GAP_OVEREXTENDED: "미국 갭 과열",
  PRE_EVENT: "이벤트 직전",
  "PRE_EVENT_*": "이벤트 직전",
  RISK_OFF: "위험회피",
};

function fmt(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(Number(value))) return "-";
  return Number(value).toFixed(digits);
}

function tagLabel(tag: string | undefined): string {
  if (!tag) return "-";
  return TAG_LABELS[tag] || tag;
}

function TagTable({ title, rows }: { title: string; rows: SignalTagRow[] }) {
  return (
    <div className="signal-block">
      <h3>{title}</h3>
      <table className="signal-table">
        <thead>
          <tr>
            <th>태그</th>
            <th>건수</th>
            <th>승률</th>
            <th>평균수익</th>
            <th>R:R</th>
            <th>EV</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.tag}>
              <td>{tagLabel(row.tag)}</td>
              <td>{row.count ?? 0}</td>
              <td>{fmt(row.win_rate_pct)}</td>
              <td>{fmt(row.avg_return_pct)}</td>
              <td>{fmt(row.avg_rr)}</td>
              <td>{fmt(row.ev_pct)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function SignalAnalyticsPanel({
  tags,
  warning,
}: {
  tags: SignalTagRow[];
  warning?: string;
}) {
  const offense = tags.filter((row) => row.type === "OFFENSE");
  const defense = tags.filter((row) => row.type === "DEFENSE");
  return (
    <section className="card" id="signal-analytics-panel">
      <h2>신호 태그 성과</h2>
      {warning ? <p className="muted">{warning}</p> : null}
      <TagTable title="공격 신호" rows={offense} />
      <TagTable title="방어 신호" rows={defense} />
    </section>
  );
}
