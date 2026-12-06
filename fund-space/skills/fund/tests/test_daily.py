"""Offline regressions for fundkit.daily; all values synthetic."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'skills/fund')]
import fundkit.daily as daily


def brief_fixture():
    return {
        'schema_version': 1,
        'as_of': '2026-12-04 17:00 周四',
        'one_liner': '先处理止损，其余不动。',
        'clock': {'weekday_cn': '周四'},
        'accounts': {
            'A': {
                'label': '自有', 'capital': 20000, 'mv_total': 10000,
                'mv_current': 9800, 'total_assets': 20000,
                'day_pnl': -50, 'day_pnl_pct': -0.25, 'cash': 10200,
                'cash_pct': 51.0, 'weighted_ret': -12.5,
                'buckets': [{'bucket': '进攻仓', 'actual_pct': 40, 'target_pct': 50},
                            {'bucket': '防守仓', 'actual_pct': 9, 'target_pct': 10}],
                'nearest_stop': [{'code': 'F1', 'name': '测试基金', 'ret': -18.2,
                                  'dist_to_stop_pp': 1.8, 'level': '接近',
                                  'judge_frozen': False}],
            },
        },
        'guard': {'A': {'risk_pct': 49.0, 'armed': False}},
        'actions': [{'acct': 'A', 'action': '赎回', 'target': '测试基金',
                     'amount': 2000, 'status': '待执行核对', 'nav_date': '2026-12-03',
                     'reason': '收益率 -25.00% ≤ 策略止损线 -20%'}],
        'forbidden': ['不追「机器人」'],
        'entry': {
            'conditions': [{'no': '①', 'name': '量能', 'met': False, 'detail': ''},
                           {'no': '②', 'name': '价格', 'met': None, 'detail': ''},
                           {'no': '③', 'name': '结构', 'met': None, 'detail': ''},
                           {'no': '④', 'name': '外部', 'met': None, 'detail': ''}],
            'hit': 0, 'auto_cov': 1, 'first_batch_ready': False, 'blockers': ['x'],
        },
        'thesis': {'available': True, 'fired': [], 'pending_actions': [], 'near': []},
        'data_quality': {
            'status': 'warn',
            'summary': {'funds': 1, 'ok': 0, 'warn': 1, 'freeze': 0,
                        'warn_codes': ['F1'], 'frozen_codes': [],
                        'degraded': ['F1: 历史源最新 2026-12-02']},
        },
        'data_health': {'nav_date': '2026-12-03', 'snapshot_date': '2026-11-01',
                        'stale': [], 'errors': {}},
    }


def check_fixture(ok=True):
    return {
        'schema_version': 1, 'ok': ok,
        'warnings': ['净值质量 warn：F1'], 'errors': [] if ok else ['行情源存在过期项'],
        'sections': {'market': {'ok': True}, 'strategy': {'ok': True},
                     'ledger': {'exists': True}},
    }


def report_fixture(ok=True):
    return {
        'schema_version': 1, 'generated_at': '2026-12-04T17:05', 'ok': ok,
        'market': {
            'indices': [{'name': '上证指数', 'price': 3350.5, 'chg_pct': 0.42}],
            'total_turnover_yi': 15600.0, 'advance_ratio_pct': 55.2,
            'gainers': [{'name': '机器人', 'chg_pct': 2.1}],
            'losers': [{'name': '煤炭', 'chg_pct': -1.2}],
            'stale': [], 'errors': [],
        },
        'check': check_fixture(ok),
        'brief': brief_fixture(),
    }


class DailyTests(unittest.TestCase):
    def test_market_digest_extracts_core_fields(self):
        mkt = {
            'indices': {'a': [
                {'name': '上证指数', 'price': 3350.5, 'chg_pct': 0.42},
                {'name': '创业板指', 'price': 2200.0, 'chg_pct': -0.5},
                {'name': '无关指数', 'price': 1, 'chg_pct': 1},
            ]},
            'turnover': {'total_turnover_yi': 15600.0},
            'breadth': {'advance_ratio_pct': 55.2},
            'sectors': {'gainers': [{'name': '机器人', 'chg_pct': 2.1}],
                        'losers': [{'name': '煤炭', 'chg_pct': -1.2}]},
            'stale_warnings': [{'block': 'sectors'}],
            'errors': {'global': 'x'},
        }
        d = daily._market_digest(mkt)
        self.assertEqual([x['name'] for x in d['indices']], ['上证指数', '创业板指'])
        self.assertEqual(d['total_turnover_yi'], 15600.0)
        self.assertEqual(d['gainers'][0]['name'], '机器人')
        self.assertEqual(d['stale'], ['sectors'])
        self.assertEqual(d['errors'], ['global'])

    def test_render_markdown_has_all_sections(self):
        md = daily.render_markdown(report_fixture())
        for heading in ('# fund-space 每日报告 2026-12-04', '## 一句话', '## 数据质量',
                        '## 市场', '## A 账户', '## 操作与禁做', '## 入场条件',
                        '## 判断台账', '## 体检摘要'):
            self.assertIn(heading, md)
        self.assertIn('先处理止损', md)
        self.assertIn('净值质量 **WARN**', md)
        self.assertIn('降级：F1: 历史源最新 2026-12-02', md)
        self.assertIn('上证指数 3350.50 +0.42%', md)
        self.assertIn('1.56万亿', md)
        self.assertIn('赎回 测试基金', md)
        self.assertIn('禁做：不追「机器人」', md)
        self.assertIn('自动项命中 0/1', md)
        self.assertIn('警告：净值质量 warn：F1', md)
        self.assertIn('不构成投资建议', md)

    def test_render_markdown_survives_empty_sections(self):
        md = daily.render_markdown({'generated_at': '2026-12-04T08:00',
                                    'ok': False, 'brief': {}, 'check': {}, 'market': {}})
        self.assertIn('## 市场', md)
        self.assertIn('指数未覆盖', md)
        self.assertIn('存在告警', md)

    def test_run_reuses_injected_bundle(self):
        bundle = {'market': {'indices': {'a': []}}, 'daily': {}}
        with patch('fundkit.cli.collect', side_effect=AssertionError('不应重新取数')), \
             patch('fundkit.cli._build_brief', return_value=(brief_fixture(), bundle)), \
             patch('fundkit.cli._check_report', return_value=check_fixture()):
            rep = daily.run(bundle=bundle)
        self.assertTrue(rep['ok'])
        self.assertEqual(rep['schema_version'], 1)
        self.assertEqual(rep['check']['ok'], True)
        self.assertEqual(rep['brief']['one_liner'], '先处理止损，其余不动。')
        self.assertIn('market', rep)

    def test_run_ok_reflects_check_failure(self):
        bundle = {'market': {'indices': {'a': []}}, 'daily': {}}
        with patch('fundkit.cli._build_brief', return_value=(brief_fixture(), bundle)), \
             patch('fundkit.cli._check_report', return_value=check_fixture(ok=False)):
            rep = daily.run(bundle=bundle)
        self.assertFalse(rep['ok'])

    def test_save_writes_md_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = daily.save(report_fixture(), out_dir=tmp)
            names = sorted(Path(p).name for p in paths)
            self.assertEqual(names, ['daily-2026-12-04.json', 'daily-2026-12-04.md'])
            saved = json.loads((Path(tmp) / names[0]).read_text(encoding='utf-8'))
            self.assertEqual(saved['schema_version'], 1)
            self.assertIn('# fund-space 每日报告', (Path(tmp) / names[1]).read_text(encoding='utf-8'))

    def test_emit_json_is_pure_and_exit_codes(self):
        buf = io.StringIO()
        with patch('sys.stdout', buf):
            rc = daily.emit(report_fixture(), json_flag=True)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())['ok'], True)

        buf = io.StringIO()
        with patch('sys.stdout', buf), patch('sys.stderr', io.StringIO()):
            rc = daily.emit(report_fixture(ok=False), json_flag=False)
        self.assertEqual(rc, 1)
        self.assertIn('存在告警', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
