from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import requests
from pypdf import PdfReader

from fixtures import make_ledger
from ledger_tool.pipeline import run_pipeline
from ledger_tool.browser_login import OfficialLogin

SECRET = 'SYNTHETIC_DO_NOT_EXPORT_123456'


class Response:
    def __init__(self, value): self.value = value
    def raise_for_status(self): pass
    def json(self): return self.value


class Session:
    def __init__(self):
        self.cookies = requests.cookies.RequestsCookieJar()
        self.cookies.set('cookie_token_v2', SECRET); self.closed = False
    def get(self, url, params, timeout):
        uid = '100000001' if params['game_biz'] == 'hkrpg_cn' else '200000001'
        return Response({'retcode': 0, 'data': {'list': [{'game_uid': uid, 'nickname': '测试角色'}]}})
    def close(self): self.closed = True


class PipelineTests(unittest.TestCase):
    def test_offline_end_to_end_and_no_cookie_in_output(self):
        with tempfile.TemporaryDirectory() as temp:
            messages = []; session = Session()
            def export(script, destination, uid, port, log):
                game = '崩铁' if script.stem == 'export_starrail' else '绝区零'
                make_ledger(destination, game, uid=uid, lag=game == '绝区零')
                return 0
            directory, result = run_pipeline(9999, Path(temp), Path(temp), log=messages.append,
                session_factory=lambda _: session, export_runner=export)
            self.assertEqual(result['pages'], 4)
            self.assertRegex(directory.name, r'^\d{4}年\d{2}月\d{2}日_\d{6}(?:_\d+)?$')
            self.assertEqual(len(PdfReader(directory / result['combined_pdf']).pages), 4)
            self.assertEqual(len(result['warnings']), 1)
            self.assertFalse(result['errors'])
            self.assertTrue(session.closed)
            self.assertEqual(len(session.cookies), 0)
            self.assertNotIn(SECRET, '\n'.join(messages))
            for path in directory.rglob('*'):
                if path.is_file(): self.assertNotIn(SECRET.encode(), path.read_bytes())

    def test_partial_export_does_not_become_a_report(self):
        with tempfile.TemporaryDirectory() as temp:
            _, result = run_pipeline(9999, Path(temp), Path(temp), log=lambda _: None,
                session_factory=lambda _: Session(), export_runner=lambda *_: 1)
            self.assertIsNone(result['combined_pdf'])
            self.assertTrue(result['errors'])

    def test_login_is_detected_without_exposing_cookie_values(self):
        messages = []
        class Client:
            def __init__(self, *args, **kwargs): pass
            def call(self, *args): return {'cookies': [{'name': 'cookie_token_v2', 'value': SECRET}]}
            def close(self): pass
        login = OfficialLogin(browser=Path('unused-browser'), log=messages.append)
        with patch('ledger_tool.browser_login.CDP', Client):
            self.assertEqual(login.wait(), login.port)
        self.assertNotIn(SECRET, '\n'.join(messages))
