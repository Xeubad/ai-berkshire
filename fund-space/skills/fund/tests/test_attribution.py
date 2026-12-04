"""Offline regressions for fundkit.attribution; all values synthetic."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'skills/fund')]
import fundkit.attribution as attr


def r(acct, code, name, mv, ret, sector=''):
    return {'acct': acct, 'code': code, 'name': name,
            'sector': sector, 'mv': mv, 'ret': ret}


def ledger_two_months():
    return {
        '2026-10-31': [r('A', 'F1', '甲基金', 1000, 0),
                       r('A', 'F2', '乙基金', 1000, 0),
                       r('A', 'F4', '清仓基金', 800, 20)],
        '2026-11-30': [r('A', 'F1', '甲基金', 1100, 10),
                       r('A', 'F2', '乙基金', 900, -10),
                       r('A', 'F3', '新增基金', 500, 5)],
    }


class AttributionTests(unittest.TestCase):
    def test_basic_contributions_and_summary(self):
        res = attr.build(ledger=ledger_two_months())
        self.assertEqual(res['schema_version'], 1)
        self.assertEqual((res['start_date'], res['end_date']),
                         ('2026-10-31', '2026-11-30'))
        self.assertEqual(res['month'], '2026-11')
        funds = {f['code']: f for f in res['funds']}
        self.assertAlmostEqual(funds['F1']['contribution'], 100.0)
        self.assertAlmostEqual(funds['F1']['period_return_pct'], 10.0)
        self.assertAlmostEqual(funds['F2']['contribution'], -100.0)
        self.assertEqual(funds['F3']['status'], 'new')
        self.assertIsNone(funds['F3']['contribution'])
        self.assertEqual(funds['F4']['status'], 'closed')
        s = res['summary']
        self.assertEqual((s['ranked'], s['contributors'], s['drags']), (2, 1, 1))
        self.assertEqual(s['new'], ['F3'])
        self.assertEqual(s['closed'], ['F4'])
        self.assertAlmostEqual(s['total_contribution'], 0.0)
        self.assertAlmostEqual(s['total_delta_mv'], -300.0)
        self.assertEqual([x['code'] for x in res['top_contributors']], ['F1'])
        self.assertEqual([x['code'] for x in res['top_drags']], ['F2'])
        self.assertAlmostEqual(res['top_contributors'][0]['pct_of_abs'], 50.0)

    def test_cost_basis_neutralizes_flows(self):
        led = {
            '2026-10-31': [r('A', 'F1', '加仓基金', 1000, 0)],
            # 期末 3000，收益 50% → 成本 2000，说明期间净买入 1000
            '2026-11-30': [r('A', 'F1', '加仓基金', 3000, 50)],
        }
        res = attr.build(ledger=led)
        f = res['funds'][0]
        self.assertAlmostEqual(f['delta_mv'], 2000.0)
        self.assertAlmostEqual(f['contribution'], 1000.0)  # 只算未实现盈亏增量

    def test_accounts_aggregate_and_totals(self):
        led = {
            '2026-10-31': [r('A', 'FA', '双账户基金', 1000, 0),
                           r('B', 'FA', '双账户基金', 500, 0)],
            '2026-11-30': [r('A', 'FA', '双账户基金', 1100, 10),
                           r('B', 'FA', '双账户基金', 550, 10)],
        }
        res = attr.build(ledger=led)
        f = res['funds'][0]
        self.assertAlmostEqual(f['contribution'], 150.0)
        self.assertAlmostEqual(f['accounts']['A']['contribution'], 100.0)
        self.assertAlmostEqual(f['accounts']['B']['contribution'], 50.0)
        self.assertAlmostEqual(res['account_totals']['A']['contribution'], 100.0)
        self.assertAlmostEqual(res['account_totals']['B']['contribution'], 50.0)

    def test_duplicate_rows_in_one_snapshot_are_summed(self):
        led = {
            '2026-10-31': [r('A', 'F1', '拆行基金', 500, 0),
                           r('A', 'F1', '拆行基金', 500, 0)],
            '2026-11-30': [r('A', 'F1', '拆行基金', 1100, 10)],
        }
        res = attr.build(ledger=led)
        f = res['funds'][0]
        self.assertAlmostEqual(f['mv0'], 1000.0)
        self.assertAlmostEqual(f['contribution'], 100.0)

    def test_invalid_ret_marks_unestimated(self):
        led = {
            '2026-10-31': [r('A', 'F1', '异常基金', 1000, -100)],
            '2026-11-30': [r('A', 'F1', '异常基金', 500, -50)],
        }
        res = attr.build(ledger=led)
        f = res['funds'][0]
        self.assertEqual(f['status'], 'unestimated')
        self.assertIsNone(f['contribution'])
        self.assertEqual(len(res['summary']['unestimated']), 1)
        self.assertIn('无法反推成本', res['summary']['unestimated'][0]['reason'])

    def test_month_anchor_and_default(self):
        led = {
            '2026-09-30': [r('A', 'F1', '甲', 100, 0)],
            '2026-10-31': [r('A', 'F1', '甲', 110, 10)],
            '2026-11-30': [r('A', 'F1', '甲', 121, 21)],
        }
        res = attr.build(month='2026-11', ledger=led)
        self.assertEqual((res['start_date'], res['end_date']),
                         ('2026-10-31', '2026-11-30'))
        default = attr.build(ledger=led)
        self.assertEqual(default['month'], '2026-11')
        explicit = attr.build(start='2026-09-30', end='2026-11-30', ledger=led)
        self.assertIsNone(explicit['month'])
        self.assertEqual(explicit['start_date'], '2026-09-30')

    def test_errors_are_explicit(self):
        led = ledger_two_months()
        with self.assertRaisesRegex(RuntimeError, '没有快照'):
            attr.build(month='2026-12', ledger=led)
        with self.assertRaisesRegex(RuntimeError, '同时给出'):
            attr.build(start='2026-10-31', ledger=led)
        with self.assertRaisesRegex(RuntimeError, '早于'):
            attr.build(start='2026-11-30', end='2026-10-31', ledger=led)
        with self.assertRaisesRegex(RuntimeError, '快照不存在'):
            attr.build(start='2026-01-01', end='2026-11-30', ledger=led)
        with self.assertRaisesRegex(RuntimeError, '月份格式'):
            attr.build(month='2026/11', ledger=led)
        with self.assertRaisesRegex(RuntimeError, '没有任何快照'):
            attr.build(ledger={})

    def test_render_markdown(self):
        md = attr.render(attr.build(ledger=ledger_two_months()))
        for token in ('# fund-space 月度归因 2026-11', '## 贡献榜', '## 拖累榜',
                      '甲基金', '乙基金', '## 新增 / 清仓', '口径说明'):
            self.assertIn(token, md)
        empty = attr.render({'start_date': '2026-10-31', 'end_date': '2026-11-30',
                             'summary': {}, 'funds': [],
                             'top_contributors': [], 'top_drags': []})
        self.assertIn('- 无', empty)

    def test_save_and_emit(self):
        res = attr.build(ledger=ledger_two_months())
        with tempfile.TemporaryDirectory() as tmp:
            paths = attr.save(res, out_dir=tmp)
            names = sorted(Path(p).name for p in paths)
            self.assertEqual(names, ['attribution-2026-11.json',
                                     'attribution-2026-11.md'])
            saved = json.loads((Path(tmp) / names[0]).read_text(encoding='utf-8'))
            self.assertEqual(saved['schema_version'], 1)
            self.assertEqual(saved['month'], '2026-11')
        buf = io.StringIO()
        with patch('sys.stdout', buf):
            rc = attr.emit(res, json_flag=True)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())['end_date'], '2026-11-30')

    def test_cli_main_exit_codes(self):
        res = attr.build(ledger=ledger_two_months())
        with patch.object(attr, 'build', return_value=res), \
             patch('sys.stdout', io.StringIO()):
            self.assertEqual(attr.main(['--json']), 0)
        err = io.StringIO()
        with patch.object(attr, 'build', side_effect=RuntimeError('账本缺失')), \
             patch('sys.stderr', err):
            self.assertEqual(attr.main([]), 2)
        self.assertIn('归因失败', err.getvalue())


class DailyIntegrationTests(unittest.TestCase):
    def test_daily_markdown_shows_attribution_section(self):
        import fundkit.daily as daily
        res = attr.build(ledger=ledger_two_months())
        md = daily.render_markdown({'generated_at': '2026-12-04T08:00', 'ok': True,
                                    'brief': {}, 'check': {}, 'market': {},
                                    'attribution': res})
        self.assertIn('## 月度归因', md)
        self.assertIn('2026-11', md)
        self.assertIn('甲基金', md)
        self.assertIn('估算贡献 +0 元', md)  # 合计 0 也要显示

    def test_daily_markdown_survives_attribution_error(self):
        import fundkit.daily as daily
        md = daily.render_markdown({'generated_at': '2026-12-04T08:00', 'ok': True,
                                    'brief': {}, 'check': {}, 'market': {},
                                    'attribution': {'error': '账本缺失'}})
        self.assertIn('## 月度归因', md)
        self.assertIn('不可用：账本缺失', md)


class DailyRunWiringTests(unittest.TestCase):
    """daily.run 的归因接线：真实取数时附带，失败降级，注入 bundle 时跳过。"""

    def _run(self, **kw):
        import fundkit.daily as daily
        with patch('fundkit.cli.collect', return_value={'market': {}}), \
             patch('fundkit.cli._build_brief', side_effect=lambda **k: ({}, k['bundle'])), \
             patch('fundkit.cli._check_report', return_value={'ok': True}):
            return daily.run(**kw)

    def test_run_attaches_attribution_when_fresh(self):
        with patch('fundkit.attribution.build',
                   return_value=attr.build(ledger=ledger_two_months())):
            rep = self._run(no_news=True)
        self.assertEqual(rep['attribution']['month'], '2026-11')
        self.assertTrue(rep['ok'])

    def test_run_degrades_when_attribution_fails(self):
        with patch('fundkit.attribution.build', side_effect=RuntimeError('boom')):
            rep = self._run(no_news=True)
        self.assertIn('boom', rep['attribution']['error'])
        self.assertTrue(rep['ok'])  # 归因失败不阻断日报

    def test_run_skips_attribution_for_injected_bundle(self):
        rep = self._run(bundle={'market': {}})
        self.assertIsNone(rep['attribution'])


if __name__ == '__main__':
    unittest.main()
