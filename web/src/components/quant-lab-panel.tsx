"use client";

import { useState } from "react";

export type QuantTagRow = {
  segment?: string;
  sample_count?: number;
  win_rate_pct?: number | null;
  avg_rr?: number | null;
  ev_pct?: number | null;
};

export type QuantCandidate = {
  candidate_id?: string;
  status?: string;
  params?: Record<string, number>;
  baseline_oos_ev?: number | null;
  candidate_oos_ev?: number | null;
  delta_ev?: number | null;
  sample_count?: number;
  mdd_ratio?: number | null;
  candidate_oos_mdd_pct?: number | null;
  oos_win_rate_pct?: number | null;
  oos_avg_rr?: number | null;
};

export type QuantLabPayload = {
  sample_count?: number;
  is_count?: number;
  oos_count?: number;
  drift?: { tag?: string; ev_pct?: number; win_rate_pct?: number }[];
  top_tags?: QuantTagRow[];
  bottom_tags?: QuantTagRow[];
  shadow?: QuantCandidate[];
  baseline_metrics?: {
    ev_pct?: number | null;
    win_rate_pct?: number | null;
    avg_rr?: number | null;
    mdd_contrib_pct?: number | null;
  };
  data_warning?: string;
};

function fmt(value: number | null | undefined, digits = 2): string {
  if (value == null || Number.isNaN(Number(value))) return "-";
  return Number(value).toFixed(digits);
}

export function QuantLabPanel({
  data,
  warning,
  onSent,
}: {
  data: QuantLabPayload;
  warning?: string;
  onSent: () => void;
}) {
  const [pending, setPending] = useState<{ type: "PROMOTE_WEIGHT_CANDIDATE" | "ROLLBACK_WEIGHTS"; candidateId?: string } | null>(null);
  const [confirmStep, setConfirmStep] = useState<1 | 2>(1);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const drift = Array.isArray(data.drift) ? data.drift : [];
  const shadow = Array.isArray(data.shadow) ? data.shadow : [];
  const base = data.baseline_metrics || {};

  async function send(type: "RUN_QUANT_LAB" | "PROMOTE_WEIGHT_CANDIDATE" | "ROLLBACK_WEIGHTS", candidateId?: string) {
    setBusy(true);
    setMsg("");
    try {
      const res = await fetch("/api/control", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          command_type: type,
          payload: candidateId ? { candidate_id: candidateId } : {},
        }),
      });
      const body = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) setMsg(body.detail || "명령 등록 실패");
      else {
        setMsg("명령을 등록했습니다.");
        onSent();
      }
    } catch {
      setMsg("명령 등록 실패");
    } finally {
      setBusy(false);
      setPending(null);
    }
  }

  return (
    <section className="card" id="quant-lab-panel">
      <h2>퀀트 랩</h2>
      {warning ? <p className="muted">{warning}</p> : null}
      {drift.length ? (
        <p className="warn">
          드리프트 경고: {drift.map((row) => `${row.tag || "-"} EV ${fmt(row.ev_pct)}% · 승률 ${fmt(row.win_rate_pct)}%`).join(" / ")}
        </p>
      ) : (
        <p className="muted">드리프트 경고 없음</p>
      )}
      <p className="muted">
        표본 {data.sample_count ?? 0}건 · IS {data.is_count ?? 0} / OOS {data.oos_count ?? 0}
      </p>
      <div className="control-actions">
        <button type="button" className="btn" disabled={busy} onClick={() => void send("RUN_QUANT_LAB")}>
          검증 실행
        </button>
        <button
          type="button"
          className="btn"
          disabled={busy}
          onClick={() => {
            setConfirmStep(1);
            setPending({ type: "ROLLBACK_WEIGHTS" });
          }}
        >
          직전 설정 복구
        </button>
      </div>
      <table className="signal-table">
        <thead>
          <tr>
            <th>구분</th>
            <th>EV</th>
            <th>승률</th>
            <th>R:R</th>
            <th>MDD %</th>
            <th>MDD 비율</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>현재 OOS</td>
            <td>{fmt(base.ev_pct)}</td>
            <td>{fmt(base.win_rate_pct)}</td>
            <td>{fmt(base.avg_rr)}</td>
            <td>{fmt(base.mdd_contrib_pct)}</td>
            <td>{base.mdd_contrib_pct == null ? "-" : "1.00"}</td>
          </tr>
          {shadow.map((row) => (
            <tr key={row.candidate_id}>
              <td>{row.candidate_id}</td>
              <td>{fmt(row.candidate_oos_ev)}</td>
              <td>{fmt(row.oos_win_rate_pct)}</td>
              <td>{fmt(row.oos_avg_rr)}</td>
              <td>{fmt(row.candidate_oos_mdd_pct)}</td>
              <td>{fmt(row.mdd_ratio)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {shadow.length === 0 ? <p className="muted">승인 대기 후보 없음</p> : null}
      <ul className="control-list">
        {shadow.map((row) => (
          <li key={`act-${row.candidate_id}`}>
            <strong>{row.candidate_id}</strong>
            <div className="muted">
              {Object.entries(row.params || {})
                .map(([key, value]) => `${key} ${value}`)
                .join(" · ") || "변경 키 없음"}
              {` · OOS EV ${fmt(row.baseline_oos_ev)} → ${fmt(row.candidate_oos_ev)}`}
            </div>
            <button
              type="button"
              className="btn"
              disabled={busy}
              onClick={() => {
                setConfirmStep(1);
                setPending({ type: "PROMOTE_WEIGHT_CANDIDATE", candidateId: row.candidate_id });
              }}
            >
              후보 승인 반영
            </button>
          </li>
        ))}
      </ul>
      {msg ? <p className="muted">{msg}</p> : null}
      {pending ? (
        <div className="confirm-modal" role="dialog" aria-modal="true">
          <div className="confirm-card">
            <p>
              {confirmStep === 1
                ? pending.type === "ROLLBACK_WEIGHTS"
                  ? "직전 설정으로 되돌릴까요?"
                  : "이 후보를 운영 설정에 반영할까요?"
                : "한 번 더 확인합니다. 실행할까요?"}
            </p>
            <div className="control-actions">
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => {
                  if (confirmStep === 1) setConfirmStep(2);
                  else void send(pending.type, pending.candidateId);
                }}
              >
                {confirmStep === 1 ? "다음" : "확인"}
              </button>
              <button type="button" className="btn" disabled={busy} onClick={() => setPending(null)}>
                취소
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
