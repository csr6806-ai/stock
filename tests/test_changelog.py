"""프로그램 변경 이력 (utils/changelog.py · 변경이력 명령).  python -m unittest tests.test_changelog"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from utils import changelog as cl


class _Project(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "proj"
        self.base = Path(self._tmp.name) / "changes"
        (self.root / "trading").mkdir(parents=True)
        (self.root / "config" / "data").mkdir(parents=True)
        (self.root / "trading" / "a.py").write_text("A = 1\nB = 2\n", encoding="utf-8")
        (self.root / "main.py").write_text("print('hi')\n", encoding="utf-8")
        (self.root / "config" / "config.py").write_text("API_KEY = 'secret'\n", encoding="utf-8")
        (self.root / "config" / "data" / "settings.json").write_text("{}", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def record(self, *args, **kw):
        return cl.record(*args, root=self.root, base=self.base, **kw)


class RecordTest(_Project):
    def test_tracked_excludes_secrets_and_runtime_data(self) -> None:
        self.assertEqual(cl.tracked_files(self.root), ["main.py", "trading/a.py"])

    def test_baseline_then_changes(self) -> None:
        base = self.record()
        self.assertEqual((base.kind, base.title), (cl.KIND_BASELINE, "기준 스냅샷 (추적 파일 2개)"))
        self.assertIsNone(self.record())  # 변경 없으면 auto 는 기록 안 함

        (self.root / "trading" / "a.py").write_text("A = 1\nB = 3\nC = 4\n", encoding="utf-8")
        (self.root / "trading" / "new.py").write_text("X = 1\n", encoding="utf-8")
        (self.root / "main.py").unlink()
        entry = self.record("점수 수정", "B 값 변경", ["B 2 → 3", "C 추가"], cl.KIND_MANUAL)
        files = {f.path: (f.status, f.added, f.removed) for f in entry.files}
        self.assertEqual(files, {
            "trading/a.py": ("modified", 2, 1),
            "trading/new.py": ("added", 1, 0),
            "main.py": ("deleted", 0, 1),
        })
        patch = cl.patch_path(entry, self.base).read_text(encoding="utf-8")
        self.assertIn("-B = 2\n+B = 3\n+C = 4\n", patch)
        self.assertIsNone(self.record())  # 스냅샷이 갱신돼 다음엔 변경 없음

    def test_manual_without_changes_still_recorded(self) -> None:
        self.record()
        entry = self.record("설정 안내 문구만 정리", kind=cl.KIND_MANUAL)
        self.assertEqual((entry.kind, entry.files, entry.patch), (cl.KIND_MANUAL, [], ""))

    def test_history_and_display(self) -> None:
        cl.add_history([{"at": "2026-10-14T10:00:00", "title": "영웅문 관심그룹 조회", "summary": "watch groups",
                         "details": ["ka01300", "ka01301"]}], base=self.base)
        self.record()
        (self.root / "trading" / "a.py").write_text("A = 9\nB = 2\n", encoding="utf-8")
        self.record("A 변경", kind=cl.KIND_MANUAL)
        entries = cl.load_entries(self.base)
        self.assertEqual([e.kind for e in entries], [cl.KIND_HISTORY, cl.KIND_BASELINE, cl.KIND_MANUAL])
        self.assertEqual(cl.summary_line(entries[0]), "#1 10/14 10:00 [과거 작업] 영웅문 관심그룹 조회")
        self.assertTrue(cl.summary_line(entries[2]).endswith("[수정] A 변경 · 파일 1개 (+1/-1)"))
        brief = cl.summary_line(entries[0], brief=True)
        self.assertIn("watch groups", brief)
        self.assertTrue(brief.startswith("#1 10/14 10:00"))
        detail = "\n".join(cl.detail_lines(entries[2]))
        self.assertIn(" - [수정] trading/a.py (+1/-1)", detail)
        self.assertIn("> 코드 diff: 변경이력 diff 3", detail)
        notice = cl.detect_notice_text(entries[2], base=self.base)
        self.assertNotIn("* 소스", notice)
        self.assertNotIn("* 내용", notice)
        self.assertIn("> 상세: 변경이력 3", notice)
        self.assertNotIn("trading/a.py", notice)
        content_lines = [
            ln for ln in notice.splitlines()
            if ln.strip().startswith("- ")
        ]
        self.assertLessEqual(len(content_lines), 3)
        auto_brief = cl.summary_line(entries[2], brief=True)
        self.assertNotIn("trading/a.py", auto_brief)

    def test_detect_notice_content_three_lines_dedupes(self) -> None:
        self.record()
        for name in ("b.py", "c.py", "d.py"):
            (self.root / "trading" / name).write_text(f"{name}=1\n{name}=2\n", encoding="utf-8")
        (self.root / "trading" / "a.py").write_text("A = 1\nB = 99\nC = 3\nD = 4\n", encoding="utf-8")
        entry = self.record(
            "다파일 변경",
            summary="첫 요약 문장",
            details=["첫 요약 문장", "상세2", "상세3", "상세4"],
            kind=cl.KIND_MANUAL,
        )
        notice = cl.detect_notice_text(entry, base=self.base)
        self.assertNotIn("* 소스", notice)
        self.assertIn("첫 요약 문장", notice)
        self.assertIn("상세2", notice)
        self.assertIn("상세3", notice)
        self.assertNotIn("상세4", notice)
        content_lines = [
            ln for ln in notice.splitlines()
            if ln.strip().startswith("- ")
        ]
        self.assertEqual(len(content_lines), 3)
        # 요약과 동일한 상세는 한 번만
        self.assertEqual(notice.count("첫 요약 문장"), 1)
        shown = "\n".join(cl.notice_user_lines({
            "title": "다파일 변경",
            "summary": "첫 요약 문장",
            "details": ["첫 요약 문장", "상세2", "상세3", "상세4"],
            "at": entry.at,
            "pr": 10,
        }))
        self.assertIn("상세4", shown)
        self.assertNotIn("trading/", shown)

    def test_auto_detect_notice_is_human_readable(self) -> None:
        """자동 감지는 raw JSON 조각 대신 영역·키 요약 3줄."""
        self.record()
        settings = self.root / "config" / "data" / "settings-default.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(
            '{\n  "auto_buy": {\n    "risk_sizing_min_scale": 0.3\n  }\n}\n',
            encoding="utf-8",
        )
        self.record()
        settings.write_text(
            '{\n  "auto_buy": {\n    "risk_sizing_min_scale": 0.3,\n'
            '    "max_soften_flags": 1,\n'
            '    "min_combined_scale": 0.35,\n'
            '    "min_order_amount_krw": 100000\n'
            "  }\n}\n",
            encoding="utf-8",
        )
        (self.root / "trading" / "auto_buy.py").write_text(
            "def evaluate_compound_soften(c, s):\n    return True, 1.0, ''\n",
            encoding="utf-8",
        )
        entry = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(entry)
        notice = cl.detect_notice_text(entry, base=self.base)
        content = [
            ln.strip()[2:] for ln in notice.splitlines() if ln.strip().startswith("- ")
        ]
        self.assertLessEqual(len(content), 3)
        self.assertGreaterEqual(len(content), 1)
        # raw JSON key:value 단독 줄이 본문이 되면 안 됨
        for ln in content:
            self.assertFalse(
                ln.strip().startswith('"max_soften_flags"')
                or ln.strip().startswith('"min_combined_scale"')
                or ln.strip().startswith('"risk_sizing_min_scale"'),
                msg=f"raw json fragment in notice: {ln!r}",
            )
        blob = "\n".join(content)
        self.assertNotIn("evaluate_compound_soften", blob)
        self.assertNotIn("max_soften_flags", blob)
        self.assertNotIn("코드:", notice)
        self.assertTrue(all("trading/" not in ln for ln in content), msg=blob)

    def test_synced_notice_fills_startup_and_shows_pr(self) -> None:
        """git 동기 알림이 있으면 재기동 감지가 요건·PR 을 쓰고 파일 경로를 알리지 않는다."""
        self.record()
        (self.root / "trading" / "a.py").write_text("A = 2\nB = 2\n", encoding="utf-8")
        manual = self.record(
            "승인 입력 오인식 수정",
            summary="예·네·전각 y 도 승인으로 받고, 메시지 편집이 대기를 깨지 않게 함",
            details=["대기 중 edited_message 무시", "한글 예/네 승인 인정"],
            kind=cl.KIND_MANUAL,
            pr=29,
        )
        self.assertIsNotNone(manual.notice_id)
        notices = cl.load_change_notices(self.root)
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["pr"], 29)
        self.assertEqual(notices[0]["files"], ["trading/a.py"])

        # 배포 머신처럼 스냅샷만 예전 상태인 경우: 동일 파일 변경 → 동기 알림 매칭
        (self.root / "trading" / "a.py").write_text("A = 1\nB = 2\n", encoding="utf-8")
        # 스냅샷을 되돌리기 위해 manifest/snapshot 을 이전 해시로 — 간단히 새 base 없이
        # 다시 파일을 바꾼 뒤 auto record
        (self.root / "trading" / "a.py").write_text("A = 9\nB = 2\n", encoding="utf-8")
        # 미적용 알림 파일이 겹치도록 notices 의 files 유지, applied 비움
        entry = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(entry)
        self.assertEqual(entry.kind, cl.KIND_MANUAL)
        self.assertEqual(entry.pr, 29)
        self.assertEqual(entry.title, "승인 입력 오인식 수정")
        notice = cl.detect_notice_text(entry, base=self.base)
        self.assertTrue(notice.startswith("#29 "), msg=notice)
        self.assertIn("예·네·전각 y", notice)
        self.assertIn("edited_message", notice)
        self.assertNotIn("trading/a.py", notice)
        self.assertIn("> 상세: 변경이력 29", notice)
        self.assertIn("> 버전: v5.82", notice)
        self.assertFalse(notice.rstrip().endswith("변경이력 2"))
        # 한 번 적용되면 재매칭 안 함
        (self.root / "trading" / "a.py").write_text("A = 10\nB = 2\n", encoding="utf-8")
        again = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(again)
        self.assertNotEqual(again.title, "승인 입력 오인식 수정")

    def test_set_notice_pr_updates_synced_file(self) -> None:
        self.record()
        (self.root / "trading" / "a.py").write_text("A = 3\n", encoding="utf-8")
        self.record("알림 PR 연결", summary="요약을 남김", details=["d1"], kind=cl.KIND_MANUAL)
        updated = cl.set_notice_pr(42, root=self.root, base=self.base)
        self.assertIsNotNone(updated)
        self.assertEqual(updated["pr"], 42)
        self.assertEqual(cl.load_change_notices(self.root)[-1]["pr"], 42)
        stamped = cl.load_entries(self.base)[-1]
        self.assertEqual(stamped.pr, 42)
        self.assertTrue(cl.summary_line(stamped).startswith("#42 "))


class BriefingTest(_Project):
    def test_briefing_entries_and_pending(self) -> None:
        self.record()
        (self.root / "trading" / "a.py").write_text("A = 1\nB = 9\n", encoding="utf-8")
        self.record("브리핑용", summary="요약", details=["d1"], kind=cl.KIND_MANUAL)
        entries = cl.briefing_entries(days=30, max_entries=5, base=self.base)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[-1]["title"], "브리핑용")
        self.assertIn("trading/a.py", entries[-1]["files"])
        pending = cl.pending_changes_summary(root=self.root, base=self.base)
        self.assertEqual(pending, {"count": 0, "paths": []})
        (self.root / "trading" / "a.py").write_text("A = 1\nB = 10\n", encoding="utf-8")
        pending = cl.pending_changes_summary(root=self.root, base=self.base)
        self.assertEqual(pending["count"], 1)
        self.assertEqual(pending["paths"], ["trading/a.py"])


class CommandTest(_Project):
    def test_list_detail_diff(self) -> None:
        from telegram.commands import changelog_cmd

        with mock.patch.object(cl, "BASE_DIR", self.base), mock.patch.object(cl, "ROOT", self.root):
            self.record()
            (self.root / "trading" / "a.py").write_text("A = 5\n", encoding="utf-8")
            self.record("A 수정", summary="A 값을 5로 맞춤", details=["테스트용"], kind=cl.KIND_MANUAL)
            listing = changelog_cmd.handle_changelog("변경이력")
            self.assertIn("[변경 이력] 최근 1건", listing)
            self.assertIn("A 수정", listing)
            self.assertIn("A 값을 5로 맞춤", listing)
            self.assertNotIn("trading/a.py", listing)
            self.assertIn("[변경 이력] A 수정", changelog_cmd.handle_changelog("/changelog 2"))
            self.assertNotIn("trading/a.py", changelog_cmd.handle_changelog("/changelog 2"))
            with mock.patch.object(changelog_cmd, "send_document") as send:
                reply = changelog_cmd.handle_changelog("변경이력 diff 2")
            self.assertTrue(send.called)
            self.assertIn("#2 diff 파일을 보냈습니다", reply)
            self.assertIn("코드 diff 가 없는", changelog_cmd.handle_changelog("변경이력 diff 1"))
            self.assertEqual(changelog_cmd.handle_changelog("변경이력 abc"), changelog_cmd.USAGE)

    def test_user_number_prefers_pr(self) -> None:
        from telegram.commands import changelog_cmd

        with mock.patch.object(cl, "BASE_DIR", self.base), mock.patch.object(cl, "ROOT", self.root):
            self.record()
            (self.root / "trading" / "a.py").write_text("A = 8\n", encoding="utf-8")
            self.record("A 수정", summary="A 값을 8로 맞춤", details=["테스트용"], kind=cl.KIND_MANUAL, pr=119)
            listing = changelog_cmd.handle_changelog("변경이력")
            self.assertIn("PR #119", listing)
            self.assertNotIn("이력 #2", listing)
            self.assertNotIn("trading/a.py", listing)
            detail = changelog_cmd.handle_changelog("변경이력 119")
            self.assertIn("[변경 이력 PR #119]", detail)
            self.assertIn("A 값을 8로 맞춤", detail)
            self.assertNotIn("trading/a.py", detail)
            self.assertEqual(cl.find_entry_by_user_number(119, self.base).pr, 119)

    def test_backfill_unmatched_local_entry_uses_pr(self) -> None:
        from telegram.commands import changelog_cmd

        with mock.patch.object(cl, "BASE_DIR", self.base), mock.patch.object(cl, "ROOT", self.root):
            self.record()
            (self.root / "trading" / "a.py").write_text("A = 12\n", encoding="utf-8")
            auto = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
            self.assertIsNotNone(auto)
            self.assertIsNone(auto.pr)
            cl.publish_change_notice(
                title="조건식 금액 상한",
                summary="누적 상한을 적용",
                details=["단타 3천만"],
                files=["trading/a.py"],
                pr=119,
                root=self.root,
            )
            listing = changelog_cmd.handle_changelog("변경이력")
            self.assertIn("PR #119", listing)
            self.assertIn("누적 상한을 적용", listing)
            self.assertNotIn("#2 ", listing)
            detail = changelog_cmd.handle_changelog("변경이력 119")
            self.assertIn("[변경 이력 PR #119]", detail)
            self.assertIn("단타 3천만", detail)

    def test_backfill_ignores_old_overlapping_notice(self) -> None:
        self.record()
        cl.publish_change_notice(
            title="예전 변경이력 수정",
            summary="예전 작업",
            details=["예전"],
            files=["trading/a.py"],
            pr=110,
            root=self.root,
        )
        notices = cl.load_change_notices(self.root)
        notices[0]["at"] = "2026-12-01T00:00:00"
        path = cl.notices_path(self.root)
        path.write_text(json.dumps(notices[0], ensure_ascii=False) + "\n", encoding="utf-8")
        (self.root / "trading" / "a.py").write_text("A = 13\n", encoding="utf-8")
        auto = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(auto)
        self.assertIsNone(auto.pr)
        attached = cl.attach_missing_prs_from_notices(root=self.root, base=self.base)
        self.assertEqual(attached, 0)
        self.assertIsNone(cl.get_entry(auto.id, self.base).pr)

    def test_newest_overlapping_notice_wins(self) -> None:
        self.record()
        cl.publish_change_notice(
            title="예전 요건",
            summary="예전 요약",
            details=["예전"],
            files=["trading/a.py", "command_guide.md"],
            pr=121,
            root=self.root,
        )
        cl.publish_change_notice(
            title="장 초반 진입 한도",
            summary="진입 한도를 5로 올림",
            details=["10:30 전 5종목"],
            files=["trading/a.py"],
            pr=125,
            root=self.root,
        )
        (self.root / "trading" / "a.py").write_text("A = 21\n", encoding="utf-8")
        entry = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(entry)
        self.assertEqual(entry.pr, 125)
        self.assertEqual(entry.title, "장 초반 진입 한도")
        notice = cl.detect_notice_text(entry, base=self.base)
        self.assertTrue(notice.startswith("#125 "), msg=notice)
        self.assertIn("> 상세: 변경이력 125", notice)

    def test_single_file_overlap_matches_notice(self) -> None:
        self.record()
        cl.publish_change_notice(
            title="한 파일만 겹침",
            summary="한 파일 변경도 PR 로 붙인다",
            details=["단일 파일"],
            files=["trading/a.py", "trading/missing.py", "main.py", "utils/none.py", "api/none.py"],
            pr=126,
            root=self.root,
        )
        (self.root / "trading" / "a.py").write_text("A = 22\n", encoding="utf-8")
        entry = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(entry)
        self.assertEqual(entry.pr, 126)

    def test_backfill_utc_notice_matches_kst_entry(self) -> None:
        self.record()
        (self.root / "trading" / "a.py").write_text("A = 23\n", encoding="utf-8")
        auto = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(auto)
        self.assertIsNone(auto.pr)
        cl.publish_change_notice(
            title="시간대만 다른 배포",
            summary="UTC 알림과 KST 재기동을 맞춘다",
            details=["9시간 차이"],
            files=["trading/other.py"],
            pr=127,
            root=self.root,
        )
        entries = cl.load_entries(self.base)
        entries[-1].at = "2026-12-21T09:45:00"
        cl._rewrite_entries(entries, self.base)
        notices = cl.load_change_notices(self.root)
        notices[-1]["at"] = "2026-12-21T00:44:24"
        cl.notices_path(self.root).write_text(
            json.dumps(notices[-1], ensure_ascii=False) + "\n", encoding="utf-8"
        )
        attached = cl.attach_missing_prs_from_notices(root=self.root, base=self.base)
        self.assertEqual(attached, 1)
        filled = cl.get_entry(auto.id, self.base)
        self.assertEqual(filled.pr, 127)
        self.assertTrue(cl.summary_line(filled).startswith("#127 "))

    def test_empty_notice_files_still_match_on_deploy(self) -> None:
        self.record()
        cl.publish_change_notice(
            title="조건식 금액 상한",
            summary="누적 상한을 적용",
            details=["단타 3천만"],
            files=[],
            pr=119,
            root=self.root,
        )
        (self.root / "trading" / "a.py").write_text("A = 11\n", encoding="utf-8")
        entry = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(entry)
        self.assertEqual(entry.pr, 119)
        self.assertEqual(entry.title, "조건식 금액 상한")
        notice = cl.detect_notice_text(entry, base=self.base)
        self.assertTrue(notice.startswith("#119 "), msg=notice)
        self.assertIn("> 상세: 변경이력 119", notice)

    def test_applied_notice_still_fills_missing_pr(self) -> None:
        """적용 표시만 남은 배포 알림도, 로컬 번호 대신 PR 번호로 다시 붙인다."""
        self.record()
        cl.publish_change_notice(
            title="매수 추격 취소 실패와 조회 오류 구분",
            summary="취소가 확인되지 않으면 재주문하지 않는다",
            details=["취소 실패 시 재주문 안 함"],
            files=["trading/a.py"],
            pr=188,
            root=self.root,
        )
        notice = cl.load_change_notices(self.root)[-1]
        cl._mark_notice_applied(str(notice["id"]), self.base)
        (self.root / "trading" / "a.py").write_text("A = 30\n", encoding="utf-8")
        entry = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(entry)
        self.assertEqual(entry.pr, 188)
        text = cl.detect_notice_text(entry, base=self.base)
        self.assertTrue(text.startswith("#188 "), msg=text)
        self.assertIn("> 상세: 변경이력 188", text)
        self.assertIn("> 버전: v5.82", text)
        self.assertNotIn("> 상세: 변경이력 177", text)

    def test_startup_keeps_new_pr_off_previous_auto_entry(self) -> None:
        """이전 자동 감지가 남아 있어도, 새 배포 알림은 이번 재기동 번호로 나간다."""
        self.record()
        (self.root / "trading" / "a.py").write_text("A = 2\n", encoding="utf-8")
        old = self.record(title="자동 감지 (프로그램 시작 시)", kind=cl.KIND_AUTO)
        self.assertIsNotNone(old)
        self.assertIsNone(old.pr)
        entries = cl.load_entries(self.base)
        entries[-1].at = "2026-12-26T21:15:00"
        cl._rewrite_entries(entries, self.base)
        cl.publish_change_notice(
            title="변경이력 번호를 PR·버전과 맞춤",
            summary="재기동 알림이 대시보드와 같은 PR 번호를 쓴다",
            details=["상세 번호는 PR 우선", "함수 이름은 알리지 않음"],
            files=["trading/a.py", "trading/b.py"],
            pr=189,
            root=self.root,
        )
        (self.root / "trading" / "b.py").write_text("def version_label():\n    return 1\n", encoding="utf-8")
        text = cl.prepare_startup_changelog(root=self.root, base=self.base)
        self.assertIsNotNone(text)
        self.assertIn("PR #189", text)
        self.assertIn("재기동 알림이 대시보드와 같은 PR 번호를 쓴다", text)
        self.assertIn("함수 이름은 알리지 않음", text)
        self.assertIn("> 상세: 변경이력 189", text)
        self.assertIn("> 버전: v5.82", text)
        self.assertNotIn("자동 감지", text)
        self.assertNotIn("version_label", text)
        self.assertNotIn("코드:", text)
        self.assertIsNone(cl.get_entry(old.id, self.base).pr)
        again = cl.prepare_startup_changelog(root=self.root, base=self.base)
        self.assertIsNone(again)

    def test_dispatch_routes(self) -> None:
        from telegram.commands.dispatch import dispatch_command

        with mock.patch("telegram.commands.changelog_cmd.handle_changelog", return_value="ok") as handler:
            self.assertEqual(dispatch_command("변경이력 3"), "ok")
            self.assertEqual(dispatch_command("changelog"), "ok")
        self.assertEqual(handler.call_count, 2)


if __name__ == "__main__":
    unittest.main()
