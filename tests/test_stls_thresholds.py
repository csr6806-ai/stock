"""stls 익절·손절 판정 및 kt00004 pl_rt 연동 검증."""

from trading.stoploss import _exit_reason, _parse_rate
from utils.kt00004_fields import holding_pl_rt, holdings_rows


def test_parse_rate_pl_rt_formats() -> None:
    assert _parse_rate("7.5000") == 7.5
    assert _parse_rate("-5.2345") == -5.2345
    assert _parse_rate("-5.23%") == -5.23
    assert _parse_rate("") == 0.0


def test_exit_reason_take_profit() -> None:
    tpr, slr = 5.0, -5.0
    assert _exit_reason(5.0, tpr, slr) == ("익절", 5.0)
    assert _exit_reason(5.01, tpr, slr) == ("익절", 5.0)
    assert _exit_reason(4.99, tpr, slr) == (None, None)


def test_exit_reason_stop_loss() -> None:
    tpr, slr = 5.0, -5.0
    assert _exit_reason(-5.0, tpr, slr) == ("손절", -5.0)
    assert _exit_reason(-5.01, tpr, slr) == ("손절", -5.0)
    assert _exit_reason(-4.99, tpr, slr) == (None, None)


def test_kt00004_stk_acnt_evlt_prst_pl_rt_take_profit() -> None:
    """명세 예시 필드명으로 익절 조건 충족."""
    result = {
        "stk_acnt_evlt_prst": [
            {
                "stk_cd": "A005930",
                "stk_nm": "삼성전자",
                "rmnd_qty": "000000000003",
                "pl_rt": "6.2500",
            },
        ],
    }
    rows = holdings_rows(result)
    assert len(rows) == 1
    pl = _parse_rate(holding_pl_rt(rows[0]))
    assert _exit_reason(pl, 5.0, -5.0) == ("익절", 5.0)


def test_kt00004_pl_rt_stop_loss() -> None:
    result = {
        "stk_acnt_evlt_prst": [
            {
                "stk_cd": "A011200",
                "stk_nm": "삼성전기",
                "rmnd_qty": "000000000010",
                "pl_rt": "-5.5000",
            },
        ],
    }
    item = holdings_rows(result)[0]
    pl = _parse_rate(holding_pl_rt(item))
    assert _exit_reason(pl, 5.0, -5.0) == ("손절", -5.0)


def test_legacy_prft_rt_fallback() -> None:
    item = {"prft_rt": "8.0", "pl_rt": ""}
    assert holding_pl_rt(item) == "8.0"
    assert _exit_reason(_parse_rate(holding_pl_rt(item)), 5.0, -5.0) == ("익절", 5.0)
