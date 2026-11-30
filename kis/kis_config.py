"""config/config.py 에서 한투 전용 상수만 로드 (키움 설정과 분리)."""

from __future__ import annotations

from dataclasses import dataclass

KIS_MODES = frozenset({"real", "paper"})


@dataclass(frozen=True)
class KisCredentials:
    mode: str
    host_url: str
    socket_url: str
    app_key: str
    app_secret: str
    cano: str
    acnt_prdt_cd: str
    hts_id: str


def load_credentials(mode: str) -> KisCredentials:
    if mode not in KIS_MODES:
        raise ValueError(f"한투 모드는 real|paper 만 지원합니다 (입력: {mode})")
    from config import config

    if mode == "paper":
        return KisCredentials(
            mode="paper",
            host_url=config.kis_paper_host_url.strip(),
            socket_url=config.kis_paper_socket_url.strip(),
            app_key=config.kis_paper_app_key.strip(),
            app_secret=config.kis_paper_app_secret.strip(),
            cano=config.kis_paper_cano.strip(),
            acnt_prdt_cd=(config.kis_paper_acnt_prdt_cd or "01").strip(),
            hts_id=config.kis_hts_id.strip(),
        )
    return KisCredentials(
        mode="real",
        host_url=config.kis_real_host_url.strip(),
        socket_url=config.kis_real_socket_url.strip(),
        app_key=config.kis_real_app_key.strip(),
        app_secret=config.kis_real_app_secret.strip(),
        cano=config.kis_real_cano.strip(),
        acnt_prdt_cd=(config.kis_real_acnt_prdt_cd or "01").strip(),
        hts_id=config.kis_hts_id.strip(),
    )


def validate_credentials(creds: KisCredentials) -> str | None:
    """설정 누락 시 사용자 안내 문장, OK 면 None."""
    missing = []
    if not creds.app_key:
        missing.append("appkey")
    if not creds.app_secret:
        missing.append("appsecret")
    if not creds.cano:
        missing.append("CANO(계좌 8자리)")
    if not creds.acnt_prdt_cd:
        missing.append("ACNT_PRDT_CD")
    if missing:
        return f"config/config.py 한투({creds.mode}) 설정이 비어 있습니다: {', '.join(missing)}"
    return None