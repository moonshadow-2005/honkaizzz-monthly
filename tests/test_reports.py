import json
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from pypdf import PdfReader

from fixtures import make_ledger
from ledger_tool.rewards_calendar import build_game, build_game_data, monday_for
from datetime import date, datetime, timedelta
import csv


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_correct_weekly_category_and_year_boundary(self):
        make_ledger(self.root, '绝区零')
        report = build_game_data('绝区零', base=self.root)
        week = next(w for w in report['weeks'] if w['week_start'] == '2026-01-05')
        self.assertEqual(week['observed'], 180)
        self.assertEqual(week['missing_parts'], [40])
        self.assertTrue(all(row['途径代码'] != 'mail_rewards' for row in week['records']))
        self.assertEqual(report['months'], ['2025-12', '2026-01'])
        self.assertEqual(monday_for((datetime(2026, 1, 5, 3, 59)-timedelta(hours=4)).date()), date(2025, 12, 29))
        self.assertEqual(monday_for((datetime(2026, 1, 5, 4)-timedelta(hours=4)).date()), date(2026, 1, 5))

    def test_summary_lag_is_not_reported_as_daily_loss(self):
        make_ledger(self.root, '绝区零', lag=True)
        with self.assertRaises(RuntimeError):
            build_game_data('绝区零', base=self.root)
        report = build_game('绝区零', base=self.root, allow_incomplete=True, create_previews=False)
        day = next(d for d in report['days'] if d['date'] == '2026-01-06')
        self.assertEqual(day['status'], 'pending_sync')
        # Hollow rewards are synchronized, so their independently missing 40 remains visible.
        week = next(w for w in report['weeks'] if w['week_start'] == '2026-01-05')
        self.assertEqual(week['status'], 'missing')
        path = self.root / report['combined_pdf']
        reader = PdfReader(path); self.assertEqual(len(reader.pages), 2)
        self.assertIn('汇总待同步', reader.pages[1].extract_text())

    def test_many_missing_days_still_fit_one_page_per_month(self):
        make_ledger(self.root, '崩铁', empty_days=True)
        report = build_game('崩铁', base=self.root, create_previews=False)
        self.assertEqual(len(report['generated']), 2)
        self.assertTrue(all(item['paper_size'] == 'A3' for item in report['generated']))
        reader = PdfReader(self.root / report['combined_pdf'])
        self.assertEqual(len(reader.pages), 2)
        self.assertGreater(float(reader.pages[0].mediabox.width), 800)

    def test_complete_months_are_kept(self):
        make_ledger(self.root, '崩铁')
        report = build_game('崩铁', base=self.root, create_previews=False)
        self.assertEqual(len(report['generated']), 2)
        self.assertEqual(report['generated'][1]['daily_missing_dates'], [])
        self.assertEqual(len(PdfReader(self.root / report['combined_pdf']).pages), 2)

    def test_report_generation_with_western_windows_stdout(self):
        make_ledger(self.root, '崩铁')
        # Redirected output on English Windows commonly defaults to cp1252.
        with io.TextIOWrapper(io.BytesIO(), encoding='cp1252', errors='strict') as output:
            with contextlib.redirect_stdout(output):
                report = build_game('崩铁', base=self.root, create_previews=False)
        reader = PdfReader(self.root / report['combined_pdf'])
        self.assertEqual(len(reader.pages), 2)
        self.assertIn('崩铁', reader.pages[0].extract_text())
        self.assertIn('2026年02月02日 03:00', reader.pages[0].extract_text())

    def test_month_with_zero_records_is_kept(self):
        make_ledger(self.root, '崩铁')
        source = self.root / '02_月报明细/全部明细.csv'
        with source.open(encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream); headers = reader.fieldnames
            rows = [row for row in reader if row['月份'] != '202512']
        with source.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=headers)
            writer.writeheader(); writer.writerows(rows)
        audit = self.root / '03_核对记录/月报完整性核对.json'
        check = json.loads(audit.read_text(encoding='utf-8'))
        check['total_rows'] = len(rows)
        for item in check['checks']:
            if item['month'] == '202512':
                for key in ['api_total', 'exported_rows', 'expected_count', 'detail_sum']:
                    item[key] = 0
        audit.write_text(json.dumps(check), encoding='utf-8')
        report = build_game('崩铁', base=self.root, create_previews=False)
        self.assertEqual(len(report['generated']), 2)
        self.assertEqual(len(report['generated'][0]['daily_missing_dates']), 31)
