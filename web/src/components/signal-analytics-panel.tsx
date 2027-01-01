"use client";

import { signalTagLabel } from "@/lib/ui-labels";

export type SignalTagRow = {
  tag?: string;
  type?: string;
  count?: number;
  win_rate_pct?: number | null;
  avg_return_pct?: number | null;
  avg_rr?: number | null;
  ev_pct?: number | null;
};

function fmt(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(Number(value))) return "-";
  return Number(value).toFixed(digits);
}

function TagTable({ title, rows }: { title: string; rows: SignalTagRow[] }) {
  return (
    <div className="signal-block">
      <h3>{title}</h3>
      <table className="signal-table">
        <thead>
          <tr>
            <th>신호</th>
            <th>건수</th>
            <th>승률</th>
            <th>평균수익</th>
            <th>손익비</th>
            <th>기대수익</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.tag}>
              <td>{signalTagLabel(row.tag)}</td>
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
      <h2>신호 성과</h2>
      {warning ? <p className="muted">{warning}</p> : null}
      <TagTable title="공격 신호" rows={offense} />
      <TagTable title="방어 신호" rows={defense} />
    </section>
  );
}
