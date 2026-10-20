"""조건검색 실시간 해제 TR(ka10174) — WebSocket CNSRCLR."""


def cnsrclr_payload(seq: str) -> dict[str, str]:
    return {"trnm": "CNSRCLR", "seq": str(seq)}
