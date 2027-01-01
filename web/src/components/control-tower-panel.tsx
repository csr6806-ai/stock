"use client";

import { useState } from "react";
import { controlCommandLabel, controlStatusLabel, controlTimeLabel, type ControlCommandType } from "@/lib/control-tower";
import { commandErrorLabel, plainKorean } from "@/lib/ui-labels";

export type ControlCommandRow = {
  id?: string;
  command_type?: string;
  status?: string;
  result_msg?: string;
  created_at?: string;
  executed_at?: string;
};

const BUTTONS: { type: ControlCommandType; label: string; confirm: boolean }[] = [
  { type: "PAUSE_AUTO_BUY", label: "자동매매 일시정지", confirm: true },
  { type: "RESUME_AUTO_BUY", label: "자동매매 재개", confirm: false },
  { type: "EMERGENCY_STOP", label: "긴급 정지", confirm: true },
  { type: "SYNC_NOW", label: "즉시 동기화", confirm: false },
  { type: "RUN_MORNING", label: "오전 추천 실행", confirm: false },
  { type: "RUN_PICK", label: "익일 추천 실행", confirm: false },
];

export function ControlTowerPanel({
  commands,
  warning,
  onSent,
}: {
  commands: ControlCommandRow[];
  warning?: string;
  onSent: () => void;
}) {
  const [pending, setPending] = useState<ControlCommandType | null>(null);
  const [confirmStep, setConfirmStep] = useState<1 | 2>(1);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  async function send(command: ControlCommandType) {
    setBusy(true);
    setMsg("");
    try {
      const res = await fetch("/api/control", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ command_type: command }),
      });
      const body = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) {
        setMsg(commandErrorLabel(body.detail));
      } else {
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
    <section className="card" id="control-tower-panel">
      <h2>제어</h2>
      {warning ? <p className="muted">{warning}</p> : null}
      <div className="control-actions">
        {BUTTONS.map((btn) => (
          <button
            key={btn.type}
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => {
              if (btn.confirm) {
                setConfirmStep(1);
                setPending(btn.type);
              } else {
                void send(btn.type);
              }
            }}
          >
            {btn.label}
          </button>
        ))}
      </div>
      {msg ? <p className="muted">{msg}</p> : null}
      <ul className="control-list">
        {commands.map((row) => (
          <li key={row.id || `${row.command_type}-${row.created_at}`}>
            <strong>{controlCommandLabel(row.command_type)}</strong> · {controlStatusLabel(row.status)}
            <div className="muted">
              {controlTimeLabel(row.created_at) || "-"}
              {row.executed_at ? ` → ${controlTimeLabel(row.executed_at)}` : ""}
            </div>
            {row.result_msg ? <div>{plainKorean(row.result_msg)}</div> : null}
          </li>
        ))}
      </ul>
      {commands.length === 0 ? <p className="muted">최근 명령이 없습니다.</p> : null}
      {pending ? (
        <div className="confirm-modal" role="dialog" aria-modal="true">
          <div className="confirm-card">
            <p>
              {confirmStep === 1
                ? pending === "EMERGENCY_STOP"
                  ? "긴급 정지를 실행할까요? 신규 매수만 멈추고 보유 종목은 팔지 않습니다."
                  : "자동매매 신규 진입을 일시정지할까요?"
                : pending === "EMERGENCY_STOP"
                  ? "한 번 더 확인합니다. 긴급 정지를 등록할까요?"
                  : "한 번 더 확인합니다. 자동매매 일시정지를 등록할까요?"}
            </p>
            <div className="control-actions">
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => (confirmStep === 1 ? setConfirmStep(2) : void send(pending))}
              >
                {confirmStep === 1 ? "다음" : "확인"}
              </button>
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => {
                  setPending(null);
                  setConfirmStep(1);
                }}
              >
                취소
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
