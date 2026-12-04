"""Offline regressions for index_map.profile; all values synthetic."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'skills/fund')]
import fundkit.index_map as im

DETAIL = {
    'code': '123456', 'name': '示例指数基金', 'ftype': '指数型',
    'index_name': '中证红利指数', 'secid': '1.000922',
    'match_source': 'index_name', 'note': None,
}
HOLDINGS = {
    'quarter': '2026-3', 'as_of': '2026-09-30',
    'rows': [
        {'stock_code': '600001', 'stock_name': '示例股份A', 'weight_pct': 10.0, 'mv_wan': 100.0},
        {'stock_code': '600002', 'stock_name': '示例股份B', 'weight_pct': 8.5, 'mv_wan': 85.0},
    ],
}
INDUSTRY = {
    'quarter': '3', 'as_of': '2026-09-30',
    'rows': [
        {'industry': '制造业', 'weight_pct': 60.0, 'mv_wan': 600.0},
        {'industry': '金融业', 'weight_pct': 20.0, 'mv_wan': 200.0},
    ],
}


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / '04-研究参考').mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def run_profile(self, holdings=HOLDINGS, industry=INDUSTRY, detail=DETAIL, **kw):
        holder = holdings if callable(holdings) else (lambda *a, **k: holdings)
        ind = industry if callable(industry) else (lambda *a, **k: industry)
        with patch.object(im.paths, 'home', return_value=self.home), \
             patch.object(im.fs, 'throttle'), \
             patch.object(im.fs, 'fetch_detail', return_value=dict(detail)), \
             patch.object(im.fs, 'fetch_fund_holdings', side_effect=holder), \
             patch.object(im.fs, 'fetch_industry_alloc', side_effect=ind):
            return im.profile(['123456'], **kw)

    def test_auto_paths_ok_with_weights(self):
        res = self.run_profile()
        self.assertEqual(res['schema_version'], 1)
        fund = res['funds'][0]
        self.assertEqual(fund['holdings']['status'], 'ok')
        self.assertEqual(fund['holdings']['top_weight_pct'], 18.5)
        self.assertEqual(fund['industry']['status'], 'ok')
        self.assertEqual(fund['industry']['rows'][0]['industry'], '制造业')
        self.assertEqual(fund['degraded'], [])
        self.assertFalse(fund['manual_patch_used'])
        self.assertFalse(res['manual_patch']['exists'])

    def test_manual_patch_fills_gap_and_index_name(self):
        patch_file = self.home / '04-研究参考' / im.MANUAL_PATCH_NAME
        patch_file.write_text(json.dumps({'schema_version': 1, 'funds': {
            '123456': {
                'index_name': '手动指数',
                'holdings': [{'stock_code': '600009', 'stock_name': '补丁股',
                              'weight_pct': 33.0}],
            }}}, ensure_ascii=False), encoding='utf-8')

        def boom(*a, **k):
            raise RuntimeError('接口不可用')

        res = self.run_profile(holdings=boom, industry=boom,
                               detail=dict(DETAIL, index_name=None, match_source=None))
        fund = res['funds'][0]
        self.assertEqual(fund['index_name'], '手动指数')
        self.assertEqual(fund['match_source'], 'manual')
        self.assertEqual(fund['holdings']['status'], 'manual')
        self.assertEqual(fund['holdings']['top_weight_pct'], 33.0)
        self.assertTrue(fund['manual_patch_used'])
        self.assertEqual(fund['industry']['status'], 'degraded')
        self.assertTrue(res['manual_patch']['exists'])
        # 行业仍应显式降级并带原因
        self.assertTrue(any('行业配置' in d for d in fund['degraded']))

    def test_no_auto_no_patch_degrades_with_reasons(self):
        def boom(*a, **k):
            raise RuntimeError('接口不可用')

        res = self.run_profile(holdings=boom, industry=boom)
        fund = res['funds'][0]
        self.assertEqual(fund['holdings']['status'], 'degraded')
        self.assertEqual(fund['industry']['status'], 'degraded')
        self.assertEqual(len(fund['degraded']), 2)
        self.assertFalse(fund['manual_patch_used'])

    def test_disabled_blocks_report_skipped(self):
        res = self.run_profile(with_holdings=False, with_industry=False)
        fund = res['funds'][0]
        self.assertEqual(fund['holdings']['status'], 'skipped')
        self.assertEqual(fund['industry']['status'], 'skipped')

    def test_broken_patch_file_reports_error(self):
        patch_file = self.home / '04-研究参考' / im.MANUAL_PATCH_NAME
        patch_file.write_text('{not json', encoding='utf-8')
        with patch.object(im.paths, 'home', return_value=self.home):
            loaded = im.load_manual_patch()
        self.assertTrue(loaded['exists'])
        self.assertIn('error', loaded)
        self.assertEqual(loaded['funds'], {})

    def test_patch_rows_used_when_fetch_disabled(self):
        patch_file = self.home / '04-研究参考' / im.MANUAL_PATCH_NAME
        patch_file.write_text(json.dumps({'funds': {'123456': {
            'holdings': [{'stock_code': '600009', 'stock_name': '补丁股',
                          'weight_pct': 12.0}]}}}, ensure_ascii=False), encoding='utf-8')
        res = self.run_profile(with_holdings=False)
        self.assertEqual(res['funds'][0]['holdings']['status'], 'manual')
        self.assertEqual(res['funds'][0]['industry']['status'], 'ok')

    def test_cli_json_is_pure_stdout(self):
        """--json 时 stdout 必须是纯 JSON，人读视图只能走 stderr。"""
        import contextlib
        import io
        fake = {'schema_version': 1, 'funds': [{
            'code': '123456', 'name': '示例指数基金', 'index_name': '中证红利指数',
            'secid': '1.000922', 'match_source': 'index_name',
            'holdings': {'status': 'skipped', 'reason': '未启用重仓股取数'},
            'industry': {'status': 'skipped', 'reason': '未启用行业配置取数'},
            'degraded': [], 'manual_patch_used': False}]}
        out, err = io.StringIO(), io.StringIO()
        with patch.object(im, 'profile', return_value=fake), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = im.main(['--codes', '123456', '--profile', '--json'])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())['schema_version'], 1)
        self.assertIn('示例指数基金', err.getvalue())

    def test_cli_text_view_without_json(self):
        import contextlib
        import io
        fake = {'schema_version': 1, 'funds': [{
            'code': '123456', 'name': '示例指数基金', 'index_name': '中证红利指数',
            'secid': '1.000922', 'match_source': 'index_name',
            'holdings': {'status': 'skipped', 'reason': '未启用重仓股取数'},
            'industry': {'status': 'skipped', 'reason': '未启用行业配置取数'},
            'degraded': [], 'manual_patch_used': False}]}
        out = io.StringIO()
        with patch.object(im, 'profile', return_value=fake), \
             contextlib.redirect_stdout(out):
            rc = im.main(['--codes', '123456', '--profile'])
        self.assertEqual(rc, 0)
        self.assertIn('示例指数基金', out.getvalue())


if __name__ == '__main__':
    unittest.main()
