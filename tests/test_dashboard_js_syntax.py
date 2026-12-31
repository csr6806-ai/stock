"""Ensure FastAPI dashboard main inline JS parses (node --check).
python -m pytest tests/test_dashboard_js_syntax.py -q
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "dashboard" / "templates" / "index.html"


class DashboardJsSyntaxTest(unittest.TestCase):
    def test_inline_script_parses(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node not installed")
        html = INDEX.read_text(encoding="utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
        # Main dashboard logic is the largest inline script (skip tiny tailwind config).
        js = max((s.strip() for s in scripts), key=len, default="")
        self.assertGreater(len(js), 1000, "main dashboard script not found")
        self.assertIn("async function boot", js)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(js)
            path = f.name
        try:
            r = subprocess.run(["node", "--check", path], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        finally:
            Path(path).unlink(missing_ok=True)

    def test_filter_results_sit_under_controls(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        pairs = [
            ('id="catPills"', 'id="feedFilterStatus"'),
            ('id="posStatusPills"', 'id="posFilterStatus"'),
            ('id="reviewDays"', 'id="reviewFilterStatus"'),
            ('id="buyStatusChips"', 'id="buyFilterStatus"'),
            ('id="sellStatusChips"', 'id="sellFilterStatus"'),
            ('id="deferStatusChips"', 'id="deferFilterStatus"'),
            ('id="analyticsDays"', 'id="analyticsFilterStatus"'),
            ('id="guardFilterChips"', 'id="guardFilterStatus"'),
            ('id="extAccountPills"', 'id="extFilterStatus"'),
            ('id="extFilterStatus"', 'id="extHoldBody"'),
            ('id="schedRunErrBtn"', 'id="schedRunFilterStatus"'),
        ]
        for before, after in pairs:
            self.assertLess(html.find(before), html.find(after), before + " -> " + after)
        self.assertIn("analyticsDaysLabel", html)
        self.assertIn("적용 기간:", html)
        self.assertIn("적용 계좌:", html)
        self.assertIn("function paintExtSort", html)
        self.assertIn("손익 ↑", html)
        self.assertIn("extSortDir<0?'↓':'↑'", html)

    def test_poll_timer_not_recursive(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        self.assertNotIn(
            "pollTimer=restartPollTimer()",
            html.replace(" ", ""),
            "restartPollTimer must not recurse into itself",
        )
        self.assertIn("pollTimer=setInterval(", html.replace(" ", ""))
        self.assertIn("}, POLL_MS)", html)

    def test_v6_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            'id="freezeBtn"',
            'id="helpOverlay"',
            'id="feedCsvBtn"',
            'id="markSeenBtn"',
            'id="errBanner"',
            "대시보드를 다시 시작하는 중입니다. 잠시 후 다시 시도해 주세요.",
            "소진 ${buy.exhausted||0}",
            "실행 ${deferred.executed||0}",
            "수량 없음",
            "name,qty,source,status,pnl_pct,entry_price,last_price,stage",
            "closed_trades:lastReview.closed_trades||[]",
            "이 기간 완료된 매매가 없습니다.",
            "function exportHasStockCode",
            "보유 종목",
            "손절 감시 없음",
            "catLabelKo(cat)",
            "ERROR:'오류'",
            "function setFrozen",
            "flashKpi",
            "stale-chip",
            "focus-visible",
        ):
            self.assertIn(needle, html, needle)

    def test_v7_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "bot-live",
            "panel-enter",
            "brand-rail",
            'id="posHeatLegend"',
            'id="guardSection"',
            'id="reviewExpandAllBtn"',
            "매매 상세 모두 펼치기",
            "매매 상세 모두 접기",
            'id="reviewExpandHint"',
            'id="eventSearchChips"',
            'id="reviewLoading"',
            "pushSearchHistory",
            "pos-row-click",
        ):
            self.assertIn(needle, html, needle)

    def test_v8_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "feed-toolbar",
            "pill-accent-on",
            'id="feedCountBadge"',
            'id="posCopyBtn"',
            'id="hideEmptyReviewBtn"',
            "기록 없는 칸 숨기기",
            "기록 없는 칸 다시 보기",
            "reviewInflight",
            "analyticsInflight",
            "매매복기 데이터를 다시 불러오는 중",
            "분석 데이터를 다시 불러오는 중",
            'id="reviewBuySec"',
            "drawer-in",
            "poll-chip",
            "positionsLoaded",
            "ondblclick",
        ):
            self.assertIn(needle, html, needle)

    def test_v9_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        login = (ROOT / "dashboard" / "templates" / "login.html").read_text(encoding="utf-8")
        for needle in (
            "mem-warn",
            "new-pulse",
            'id="posCountBadge"',
            'id="copyAnalyticsBtn"',
            "health-asof",
            "healthAbs",
        ):
            self.assertIn(needle, html, needle)
        self.assertIn("border-teal-500/40", login)

    def test_v10_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "toast-in",
            "hdr-compact",
            "empty-accent",
            "export-btn",
            "lastToast",
            "showFreezeBanner",
            "err-banner.soft",
        ):
            self.assertIn(needle, html, needle)

    def test_v11_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "fab-top:active",
            "bot-stopped",
            'id="kpiStopsJump"',
            'id="positionsCard"',
            "feedScrollTop",
            "doRefresh",
            "권한/차단",
        ):
            self.assertIn(needle, html, needle)

    def test_v12_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "poll-urgent",
            "min-w-11",
            "position:sticky",
            "details[open]",
            "Digit1",
            "visibilitychange",
            "# filter",
        ):
            self.assertIn(needle, html, needle)

    def test_v13_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "is-busy",
            "desktop-tabs .tab-btn.is-active::after",
            "fab-top.is-shown",
            "#reviewSummary",
            "help-panel kbd",
            "posSearch",
            "posSort",
            "doRefresh(true)",
            "toggleSseFromDot",
            "es.focus()",
        ):
            self.assertIn(needle, html, needle)

    def test_v14_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "err-slide",
            "scale(1.04)",
            "#posHeatLegend",
            "win-ring.is-hot",
            "is-elevated .brand-rail",
            "pollPill",
            "activeCat=ids",
            "reviewSearch",
            "posSearch' && e.key==='Escape'",
            "봇상태 복사",
        ):
            self.assertIn(needle, html, needle)

    def test_help_drawer_open_classes(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        self.assertIn(".help-bg.is-open", html)
        self.assertIn(".drawer-bg.is-open", html)
        self.assertIn("el.classList.add('is-open')", html)
        self.assertIn("el.hidden=true", html)
        # help overlay must not live in <head>
        head = html.split("</head>", 1)[0]
        self.assertNotIn('id="helpOverlay"', head)

    def test_v15_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "data-toast-close",
            "font-weight:700",
            "empty-accent",
            "padding:.3rem",
            'id="versionChip"',
            "feedExpanded",
            "e.key==='h'",
            "asOfText",
            "버전 복사",
            "알림 꺼짐",
        ):
            self.assertIn(needle, html, needle)

    def test_v16_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "#freezeBtn.btn-active",
            "#feed details:hover",
            "#healthStrip",
            "#reviewDays .pill-accent-on",
            "fab-top { border-color",
            "e.key==='m'",
            "메모리 복사됨",
            "e.key==='n'",
            "Shift+C",
            "포지션 필터 초기화",
        ):
            self.assertIn(needle, html, needle)

    def test_v17_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        login = (INDEX.parent / "login.html").read_text(encoding="utf-8")
        for needle in (
            "#errBannerRetry",
            "#posBody tr:focus-within",
            "#analyticsDays .pill-accent-on",
            ".drawer-panel::before",
            "e.key==='l'",
            "검색 초기화",
            "e.key==='a'",
            "e.key==='g'",
            "e.key==='s'",
        ):
            self.assertIn(needle, html, needle)
        self.assertIn("login-version-chip", login)
        self.assertIn("letter-spacing", login)

    def test_v18_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "sse-label.is-muted",
            "#catPills button:hover",
            "#panel-review details[open]",
            "max-width:min(280px",
            "dash-sticky.is-elevated { border-bottom-color",
            "e.key==='l'",
            "reviewCount",
            "e.key==='n'",
            "다크 테마",
            "e.key==='b'",
        ):
            self.assertIn(needle, html, needle)

    def test_v19_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "markSeenBtn.is-flash",
            "posSortBtn.is-on",
            "#analyticsMeta:hover",
            ".bottom-tabs { border-top",
            ".help-panel h2",
            "e.key==='o'",
            "REVIEW_DAYS.indexOf",
            "ANALYTICS_DAYS.indexOf",
            "e.key==='e'",
            "e.key==='w'",
        ):
            self.assertIn(needle, html, needle)

    def test_v20_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            ".err-banner.soft { padding-left",
            "#feedLimitBtn { font-variant-numeric:tabular-nums",
            "#winRingTxt { font-variant-numeric:tabular-nums",
            "analytics-grid",
            "#versionChip { border-color",
            "e.key==='x'",
            "e.key==='z'",
            "e.key==='q'",
            "e.key==='k'",
            "e.key==='j'",
            "Shift+C",
        ):
            self.assertIn(needle, html, needle)

    def test_v21_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            ".nav-menu-btn:hover",
            'id="navMenuBtn"',
            "#scrollTopFab.is-shown { transform",
            "#posCountBadge { font-weight:600",
            ".help-panel kbd { border-color",
            "e.key==='i'",
            "e.key==='v'",
            "e.key==='0'",
            "e.key===','",
            "e.key==='.'",
            "Shift+C",
            "paintNavMenu",
            "toggleTheme",
        ):
            self.assertIn(needle, html, needle)

    def test_v22_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "#refreshBtn.is-busy { border-color",
            ".export-btn { letter-spacing",
            "#freezeBtn:not(.btn-active)",
            "#kpiStopsJump:hover",
            "#botBadge { font-variant-numeric:tabular-nums",
            "e.shiftKey){ e.preventDefault(); setTab('review'); document.querySelectorAll('#panel-review details.review-item').forEach(d=>d.open=true)",
            "e.shiftKey){ e.preventDefault(); setTab('review'); document.querySelectorAll('#panel-review details.review-item').forEach(d=>d.open=false)",
            "e.key==='4'",
            "e.key==='5'",
            "e.key==='6'",
            "Shift+C",
            "Shift+E",
        ):
            self.assertIn(needle, html, needle)

    def test_v23_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "#helpBtn:hover",
            "#pollIntervalBtn { font-variant-numeric:tabular-nums",
            "#feedCountBadge { letter-spacing",
            "#reviewSearch { letter-spacing",
            "#sseLabel:not(.is-muted)",
            "reviewSearch' && e.key==='Escape'",
            "e.key==='7'",
            "e.key==='8'",
            "e.key==='9'",
            "e.key===';'",
            "Shift+C",
            "analyticsDays=30",
        ):
            self.assertIn(needle, html, needle)

    def test_v24_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "#themeBtn:hover",
            "#expandAllBtn { letter-spacing",
            "#kpiBuyJump:hover",
            "#closeHelpBtn:hover",
            "#posHeatLegend { letter-spacing",
            "e.key==='['",
            "e.key===']'",
            "e.key==='-'",
            "e.key==='='",
            "e.key===\"'\"",
            "Shift+C",
            "openBrief()",
        ):
            self.assertIn(needle, html, needle)

    def test_v25_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "#collapseAllBtn { letter-spacing",
            "#kpiSellJump:hover",
            "#closeBriefBtn:hover",
            "#markSeenBtn { letter-spacing",
            "#reviewLoading",
            "e.code==='Backquote'",
            "(e.key==='x'||e.key==='X') && e.shiftKey",
            "(e.key==='z'||e.key==='Z') && e.shiftKey",
            "(e.key==='q'||e.key==='Q') && e.shiftKey",
            "e.code==='Period' && e.shiftKey",
            "Shift+C",
            "feedCard",
        ):
            self.assertIn(needle, html, needle)

    def test_v26_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "#posCopyBtn { letter-spacing",
            "#hideEmptyReviewBtn:hover",
            "copyDashUrl",
            "#toastMuteBtn { letter-spacing",
            "#kpiBriefBtn:hover",
            "e.code==='Backslash'",
            "(e.key==='a'||e.key==='A') && e.shiftKey",
            "(e.key==='f'||e.key==='F') && e.shiftKey",
            "(e.key==='l'||e.key==='L') && e.shiftKey",
            "(e.key==='l'||e.key==='L') && e.shiftKey",
            "Shift+C",
            "downloadReviewBtn",
        ):
            self.assertIn(needle, html, needle)

    def test_v27_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "#reviewExpandAllBtn { letter-spacing",
            "#reviewCollapseAllBtn { letter-spacing",
            "#copyReviewBtn:hover",
            "#posPnlFilterBtn:hover",
            "#guard30Btn:hover",
            "(e.key==='y'||e.key==='Y') && e.shiftKey",
            "(e.key==='u'||e.key==='U') && e.shiftKey",
            'id="panel-history"',
            "(e.key==='m'||e.key==='M') && e.shiftKey",
            "(e.key==='j'||e.key==='J') && e.shiftKey",
            "Shift+C",
            "REVIEW_DAYS[0]",
        ):
            self.assertIn(needle, html, needle)

    def test_v28_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "#csvBtn { letter-spacing",
            "#feedCsvBtn { letter-spacing",
            "#downloadReviewBtn { letter-spacing",
            "#copyAnalyticsBtn:hover",
            "snapReviewDays",
            "(e.key==='g'||e.key==='G') && e.shiftKey",
            "(e.key==='h'||e.key==='H') && e.shiftKey",
            "(e.key==='p'||e.key==='P') && e.shiftKey",
            "(e.key==='v'||e.key==='V') && e.shiftKey",
            "e.code==='Comma' && e.shiftKey",
            "Shift+C",
            "guardSection",
        ):
            self.assertIn(needle, html, needle)

    def test_guard_review_ux_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "exitDetailList",
            "guardReasonList",
            "guardEventList",
            "guardFilterChips",
            "renderGuardAnalytics",
            "exit_reason_full",
            "guard_events",
            "hdrElevated",
            "paintHeaderScroll",
            "reviewGuide",
            "reviewLessons",
            "reviewClosedSec",
            "closedTradeRows",
            "renderClosedTrades",
            "exit_details",
            "next_action",
            "청산 결과 · 다음 행동",
            "최근 청산 상세",
            "exits.map(t=>",
            "보유기간 매도 점검",
            "다음 거래일 10:00",
            "reviewHoldSec",
            "renderHoldChecks",
            "renderHoldFailures",
            "holdFailRows",
            "매도 실패",
            "실패 이후",
            "follow_status",
            "실패 뒤 전량 매도",
            "Shift+C",
        ):
            self.assertIn(needle, html, needle)
        self.assertNotIn("exits.slice(0,15)", html)
        self.assertNotIn("${escapeHtml(h.name)} (${escapeHtml(h.code)})", html)
        self.assertIn("수량 ${escapeHtml(String(t.qty))}주", html)
        self.assertIn("t.qty?` · 수량 ${escapeHtml(String(t.qty))}주`", html)

    def test_maemae_review_and_analytics_visibility(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "매매복기",
            "pnlChartWrap",
            "pnlEmptyDetail",
            "mode_trip_counts",
            "maintainAspectRatio:false",
            "bg-slate-800 text-slate-100",
            "text-slate-800 dark:text-slate-100",
            "Shift+C",
        ):
            self.assertIn(needle, html, needle)

    def test_ui_audit_regressions(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        compact = html.replace(" ", "")
        self.assertIn("lastEventQuery", html)
        self.assertIn("sameQuery=lastEventQuery===queryKey", compact)
        self.assertIn("requestLimit=recordFilter?500:feedLimit", compact)
        self.assertIn("summary.deploy_count", html)
        self.assertIn("summary.error_count", html)
        self.assertNotIn("schedTimelinePinned", html)
        self.assertNotIn("scrollIntoView({block:'nearest'})", html)
        self.assertIn("window.scrollTo(0,0)", compact)
        self.assertIn(
            "filter(r=>(schedRunFilter!=='error'||r.status==='error'))",
            compact,
        )
        self.assertNotIn("visibleKeys.has(r.job_key)", html)
        self.assertIn("매도/손절/익절", html)
        self.assertIn("TAKE:'익절'", html.replace(" ", ""))
        cases = (ROOT / "docs" / "DASHBOARD_UI_TEST_CASES.md").read_text(encoding="utf-8")
        for needle in (
            "매수 필터",
            "배포/오류",
            "최근 실행 이력",
            "불러오는 중",
            "한투 현금",
            "필터를 바꿔도",
            "매도/손절/익절",
        ):

            self.assertIn(needle, cases, needle)

    def test_password_change_controls_present(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            'id="panel-password"',
            'id="passwordForm"',
            'id="currentPassword"',
            'id="newPassword"',
            'id="confirmPassword"',
            "/account/password",
            'data-tab="password"',
            "비밀번호 변경",
        ):
            self.assertIn(needle, html, needle)

    def test_defer_budget_plain_labels(self) -> None:
        html = INDEX.read_text(encoding="utf-8")
        for needle in (
            "매도한도 초과 보류",
            "예수금 부족이 아니라",
            "reason_detail",
            "status_label",
            "한도보류",
        ):
            self.assertIn(needle, html, needle)


if __name__ == "__main__":
    unittest.main()
