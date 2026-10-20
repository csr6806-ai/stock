"""WebSocket 수신 데이터 — 터미널용 짧은 로그."""

from __future__ import annotations

from typing import Any


def log_ws_inbound(data: dict[str, Any]) -> None:
    trnm = str(data.get("trnm") or "?")
    if trnm == "REAL":
        chunks: list[str] = []
        for row in data.get("data") or []:
            if not isinstance(row, dict):
                continue
            item = row.get("item") or ""
            typ = row.get("type") or ""
            values = row.get("values") or {}
            if values.get("841") is not None:
                chunks.append(f"CNSR {values.get('9001') or item} a={values.get('843')}")
            else:
                chunks.append(f"{item}/{typ} p={values.get('10', '')}")
        body = " | ".join(chunks[:4])
        if len(chunks) > 4:
            body += f" +{len(chunks) - 4}"
        print(f"[ws] REAL {body or '-'}", flush=True)
        return

    if trnm in ("REG", "REMOVE"):
        print(
            f"[ws] {trnm} code={data.get('return_code')} msg={data.get('return_msg') or ''}",
            flush=True,
        )
        return

    if trnm in ("CNSRLST", "CNSRREQ", "CNSRCLR", "LOGIN"):
        extra = data.get("seq") or data.get("return_msg") or ""
        print(f"[ws] {trnm} {extra}".strip(), flush=True)
        return

    if trnm == "PING":
        print("[ws] PING", flush=True)
        return

    keys = ", ".join(list(data.keys())[:6])
    print(f"[ws] {trnm} ({keys})", flush=True)
