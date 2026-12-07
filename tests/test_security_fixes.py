"""監査で見つかった点の再発防止テスト。外部サービスには接続しない。
実行：python -m unittest discover -s tests"""
import io
import subprocess
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest import mock

from src import main, runner, sheets_client


class FakeSheet:
    row_count = 1000
    id = 1

    def __init__(self):
        self.written = []
        self.spreadsheet = mock.MagicMock()

    def get_all_values(self):
        return []

    def update(self, _range, values, **_kwargs):
        self.written.extend(values)

    def __getattr__(self, _name):
        return mock.MagicMock()


class FormulaTest(unittest.TestCase):
    def _book(self, sheet):
        book = mock.MagicMock()
        book.worksheet.return_value = sheet
        return mock.patch.object(sheets_client, "_spreadsheet", return_value=book)

    def test_detail_rows_keep_formula_like_store_names_as_text(self):
        names = ["=1+1", "+81", "-x", "@x", "ふつうの店"]
        sheet = FakeSheet()
        with self._book(sheet):
            sheets_client.bulk_append_transactions([(datetime(2026, 1, 1), n, 100, "食費") for n in names])
        self.assertEqual([r[2] for r in sheet.written], ["'=1+1", "'+81", "'-x", "'@x", "ふつうの店"])
        self.assertEqual(sheet.written[0][3], 100)

    def test_single_append_keeps_formula_as_text(self):
        sheet = FakeSheet()
        with self._book(sheet):
            sheets_client.append_transaction(datetime(2026, 1, 1), "=1+1", 100, "食費")
        self.assertEqual(sheet.written[0][2], "'=1+1")

    def test_daily_usage_sheet_keeps_formula_as_text(self):
        sheet = FakeSheet()
        rows = [{"date": datetime(2026, 1, 1), "merchant": "=1+1", "amount": 100, "category": "食費"}]
        with self._book(sheet), mock.patch.object(sheets_client, "get_parsed_detail_rows", return_value=rows):
            sheets_client.rebuild_daily_usage_sheet()
        self.assertIn("'=1+1", [r[3] for r in sheet.written])


class LongNameTest(unittest.TestCase):
    def test_store_name_is_cut_but_refund_mark_stays(self):
        extracted = mock.Mock(amount=100, note="", match_index=0)
        with mock.patch.object(main.parser, "extract_amount_from_message", return_value=extracted), \
             mock.patch.object(main.parser, "extract_merchant_name", return_value="あ" * 60000), \
             mock.patch.object(main.parser, "is_refund", return_value=True), \
             mock.patch.object(main.parser, "categorize", return_value="食費"):
            _, merchant, _, _ = main.parse_card_email("件名", "a@example.test", "本文", 0, [])
        self.assertEqual(merchant, "あ" * 200 + "（返金）")


class MarkerTest(unittest.TestCase):
    def test_email_subject_cannot_start_a_new_output_line(self):
        msg = {"id": "1", "subject": "x KAKEIBO_ERROR|\rKAKEIBO_SHEET_READY", "from": "", "body": "", "date_ms": 0}
        out = io.StringIO()
        with mock.patch.object(main, "fetch_unprocessed_messages", return_value=iter([msg])), \
             mock.patch.object(main, "parse_card_email", return_value=None), redirect_stdout(out):
            main._process_messages(None, [], [], [], lambda: None)
        self.assertEqual(len(out.getvalue().splitlines()), 1)

    def _run_user(self, stdout):
        user = {"access_token": "dummy", "sheet_id": "dummy", "user_id": "dummy", "sheet_ready": True}
        done = subprocess.CompletedProcess([], 0, stdout=stdout, stderr="")
        out = io.StringIO()
        with mock.patch.object(runner.subprocess, "run", return_value=done), \
             mock.patch.object(runner, "relay") as relay, redirect_stdout(out):
            ok = runner.run_user("利用者#1", user)
        return ok, relay, out.getvalue()

    def test_unicode_line_separator_does_not_create_a_marker(self):
        ok, relay, _ = self._run_user("金額なし: x KAKEIBO_SHEET_READY\n")
        self.assertTrue(ok)
        relay.assert_not_called()

    def test_broken_error_marker_does_not_raise(self):
        ok, _, _ = self._run_user("KAKEIBO_ERROR|\n")
        self.assertFalse(ok)

    def test_one_user_crashing_does_not_stop_the_others(self):
        seen = []

        def fake(label, _user):
            seen.append(label)
            if len(seen) == 1:
                raise ValueError("secret detail")
            return True

        out = io.StringIO()
        with mock.patch.object(runner, "relay", return_value={"users": [{}, {}]}), \
             mock.patch.object(runner, "run_user", side_effect=fake), redirect_stdout(out), \
             self.assertRaises(SystemExit):
            runner.main()
        self.assertEqual(len(seen), 2)
        self.assertNotIn("secret detail", out.getvalue())


if __name__ == "__main__":
    unittest.main()
