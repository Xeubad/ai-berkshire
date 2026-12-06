"""Offline regressions for scripts/daily_brief.py and scripts/fund_patrol.py."""
import sys
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import daily_brief as db  # noqa: E402
import fund_patrol as pat  # noqa: E402


def stop(acct, code, ret, dist, level, frozen=False, reasons=None):
    return {'acct': acct, 'code': code, 'name': f'基金{code}', 'ret': ret,
            'dist_to_stop_pp': dist, 'level': level, 'threshold_pct': -20.0,
            'judge_frozen': frozen, 'freeze_reasons': reasons or [],
            'nav_date': '2026-12-04', 'amount': 1000.0}


def report(stops_a=None, stops_b=None, guard_armed=False, freeze=0,
           frozen=None, stale=None, ok=False):
    return {
        'schema_version': 1, 'generated_at': '2026-12-05T21:00', 'ok': ok,
        'market': {'indices': []},
        'check': {'ok': ok, 'sections': {'market': {'ok': True},
                                         'strategy': {'ok': True},
                                         'ledger': {'exists': True}},
                  'warnings': [], 'errors': []},
        'brief': {
            'one_liner': '先处理止损，其余不动。',
            'accounts': {
                'A': {'mv_current': 10000.0, 'cash': 4250.0, 'cash_pct': 42.5,
                      'weighted_ret': -5.0, 'day_pnl': -300.0, 'day_pnl_pct': -2.5,
                      'nearest_stop': stops_a or []},
                'B': {'mv_current': 12000.0, 'cash': 3000.0, 'cash_pct': 25.0,
                      'weighted_ret': -8.0, 'day_pnl': -260.0, 'day_pnl_pct': -2.2,
                      'nearest_stop': stops_b or []},
            },
            'actions': [{'acct': 'A', 'action': '赎回', 'target': '基金X',
                         'amount': 700.0, 'status': '待执行核对',
                         'nav_date': '2026-12-04'}],
            'data_health': {'market_ok': True, 'stale': stale or [],
                            'errors': {}, 'nav_date': '2026-12-04',
                            'snapshot_date': '2026-11-01', 'quality': 'ok',
                            'quality_frozen': [], 'nav_degraded': []},
            'data_quality': {'status': 'freeze' if freeze else 'ok',
                             'summary': {'funds': 19, 'ok': 19 - freeze,
                                         'warn': 0, 'freeze': freeze,
                                         'frozen_codes': frozen or [],
                                         'warn_codes': [], 'degraded': []}},
            'guard': {'A': {'armed': guard_armed, 'risk_pct': 45.0,
                            'weighted_ret': -5.0,
                            'events': [{'detail': '距激活线 5.00pp'}]},
                      'B': {'armed': False, 'risk_pct': 55.0,
                            'weighted_ret': -8.0, 'events': []}},
            'entry': {'conditions': [
                          {'no': '①', 'name': '量能', 'met': False, 'detail': '近3日 1.82万亿'},
                          {'no': '②', 'name': '价格', 'met': False, 'detail': '上证 3600.00'},
                          {'no': '③', 'name': '结构', 'met': None, 'detail': '取不到'},
                          {'no': '④', 'name': '外部', 'met': None, 'detail': '人工'}],
                      'hit': 0, 'auto_cov': 2, 'first_batch_ready': False},
            'forbidden': ['A：不得摊平 基金X', '不追「半导体」'],
            'thesis': {'available': True, 'fired': [], 'pending_actions': []},
        },
        'attribution': {'month': '2026-11', 'start_date': '2026-10-26',
                        'end_date': '2026-11-01',
                        'summary': {'total_contribution': 218.0, 'ranked': 14,
                                    'total_mv0': 17000.0, 'total_mv1': 23000.0},
                        'top_contributors': [{'name': '甲基金', 'code': '000001',
                                              'contribution': 88.0}],
                        'top_drags': [{'name': '乙基金', 'code': '000002',
                                       'contribution': -56.0}]},
    }


class AnomalyTests(unittest.TestCase):
    def test_stop_breach_and_frozen_note(self):
        rep = report(stops_a=[stop('A', '000000', -25.10, -5.10, '破线')],
                     stops_b=[stop('B', '999999', -21.40, -1.40, '破线',
                                   frozen=True, reasons=['QDII 净值滞后'])])
        anoms = db.collect_anomalies(rep)
        self.assertEqual(len(anoms), 2)
        self.assertEqual({a['kind'] for a in anoms}, {'stop_breach'})
        self.assertIn('-25.10%', anoms[0]['text'])
        self.assertIn('-5.10pp', anoms[0]['text'])
        self.assertIn('判定冻结', anoms[1]['text'])

    def test_guard_activation(self):
        rep = report(guard_armed=True)
        texts = [a['text'] for a in db.collect_anomalies(rep)]
        self.assertTrue(any('回撤守卫' in t and 'A 账户' in t for t in texts))

    def test_nav_freeze_and_stale(self):
        rep = report(freeze=2, frozen=['000001', '000002'],
                     stale=[{'block': 'a_indices'}])
        kinds = {a['kind'] for a in db.collect_anomalies(rep)}
        self.assertIn('nav_freeze', kinds)
        self.assertIn('stale_market', kinds)

    def test_clean_report_has_no_anomalies(self):
        rep = report(stops_a=[stop('A', '000003', -10.0, 10.0, '接近')])
        self.assertEqual(db.collect_anomalies(rep), [])


class RenderTests(unittest.TestCase):
    def test_briefing_has_all_sections_and_numbers(self):
        rep = report(stops_a=[stop('A', '000000', -25.10, -5.10, '破线')])
        md = db.render_briefing(rep)
        for head in ('## 一句话', '## 异常项', '## 账户概览', '## 数据健康',
                     '## 风险距离', '## 入场状态', '## 今日禁做', '## 月度归因'):
            self.assertIn(head, md)
        self.assertIn('先处理止损', md)
        self.assertIn('10,000.00', md)
        self.assertIn('破线', md)
        self.assertIn('218 元', md)  # 归因整数元
        self.assertIn('不追「半导体」', md)

    def test_snapshot_age_hint(self):
        rep = report()
        md = db.render_briefing(rep)
        self.assertIn('34 天前', md)


class PatrolGateTests(unittest.TestCase):
    def test_weekday_session_boundaries(self):
        self.assertTrue(pat.in_trading_session(datetime(2026, 12, 4, 9, 30)))
        self.assertTrue(pat.in_trading_session(datetime(2026, 12, 4, 15, 0)))
        self.assertFalse(pat.in_trading_session(datetime(2026, 12, 4, 9, 29)))
        self.assertFalse(pat.in_trading_session(datetime(2026, 12, 4, 15, 1)))
        self.assertFalse(pat.in_trading_session(datetime(2026, 12, 5, 10, 0)))  # 周六

    def test_alert_contains_actions(self):
        now = datetime(2026, 12, 5, 14, 30)
        rep = report(stops_a=[stop('A', '000000', -25.10, -5.10, '破线')])
        md = pat.render_alert(rep, db.collect_anomalies(rep), now)
        self.assertIn('异常提醒 2026-12-05 14:30', md)
        self.assertIn('止损破线', md)
        self.assertIn('建议动作', md)
        self.assertIn('赎回 基金X', md)


if __name__ == '__main__':
    unittest.main()
