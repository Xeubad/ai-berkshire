"""Offline regressions for advice; all numbers below are synthetic fixtures."""
import copy
import datetime
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'skills/fund')]
import fundkit.cli as fund
import fundkit.position as ps
import fundkit.risk_budget as rb

STRATEGY = json.loads((ROOT / '01-投资规划/策略.json').read_text())


def holding(code='TEST01', **extra):
    row = dict(code=code, name='测试权益基金', sector='宽基指数', mv=2000,
               ret=-25, snapshot_date='2026-11-05', snap_nav=1.,
               snap_nav_date='2026-11-04')
    row.update(extra)
    return row


def account(acct='A', h=None, nav=None):
    h = h or holding()
    if nav is None:
        nav = {h['code']: dict(nav_acc=1., date='2026-11-06')}
    return ps.analyse_account(acct, STRATEGY['accounts'][acct], [h], nav,
                              STRATEGY, '2026-11-06')


def daily(acc):
    return dict(snapshot_date='2026-11-05', market_latest_nav_date='2026-11-06',
                accounts={acc['account']: acc})


def decision(acc):
    with patch.object(fund, '_load_strategy', return_value=copy.deepcopy(STRATEGY)):
        return fund.decide({'daily': daily(acc)}, {}, {}, {},
                           dict(conditions=[], hit=0, auto_cov=0, first_batch_ready=False))


def plan(p, **overrides):
    args = dict(stop_loss=-.2, exempt_stop={'黄金'}, rc_cap=20, hivol_cap=12,
                hivol_thr=30, tp_rows=[], thin_codes=[], force_exit_codes=[],
                min_trade=200)
    args.update(overrides)
    return rb._plan({p['code']: p['cur_mv']/20000}, [p], [], {}, {}, True, 20000, **args)


class AdviceSafetyTests(unittest.TestCase):
    def test_missing_or_invalid_nav_freezes_both_interfaces(self):
        cases = [
            (holding(snap_nav=None), {'TEST01': dict(nav_acc=1., date='2026-11-06')}),
            (holding(), {}),
            (holding(), {'TEST01': dict(nav_acc=1.5, date='2026-11-06')}),
            (holding(), {'TEST01': dict(nav_acc=1., date=None)}),
            (holding(snap_nav_date='2026-11-01'),
             {'TEST01': dict(nav_acc=1., date='2026-11-03')}),
            (holding(), {'TEST01': dict(nav_acc=float('nan'), date='2026-11-06')}),
        ]
        for h, nav in cases:
            with self.subTest(h=h, nav=nav):
                acc = account(h=h, nav=nav)
                self.assertTrue(acc['positions'][0]['judge_frozen'])
                self.assertFalse(any(e['type'] == '止损触发' for e in ps.classify(acc, STRATEGY)))
                self.assertFalse(any(a['action'] == '赎回' for a in decision(acc)['actions']))

    def test_gold_exempt_in_brief(self):
        d = decision(account(h=holding(sector='黄金')))
        self.assertEqual(d['accounts']['A']['stop_breached'], [])
        self.assertFalse(any(a['action'] == '赎回' for a in d['actions']))

    def test_projection_cannot_trigger_stop(self):
        acc = account(h=holding(ret=-18))
        acc['positions'][0]['proj_still_breached'] = True
        self.assertEqual(decision(acc)['accounts']['A']['stop_breached'], [])

    def test_stop_has_amount_date_reason_and_separate_account(self):
        for acct, expected_weight in [('A', 10.), ('B', 13.33)]:
            acc = account(acct)
            action = decision(acc)['actions'][0]
            self.assertEqual(action.get('amount'), 2000.)
            self.assertEqual(action.get('nav_date'), '2026-11-06')
            self.assertEqual(action['acct'], acct)
            self.assertNotIn('TEST01', action['target'])
            self.assertIn('-25.00%', action['reason'])
            self.assertEqual(acc['positions'][0]['weight'], expected_weight)

    def test_small_hard_stop_not_suppressed_by_rebalance_minimum(self):
        p = account(h=holding(mv=80))['positions'][0]
        orders, weights, _, _ = plan(p)
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]['priority'], 'P0')
        self.assertEqual(orders[0]['amount'], 80)
        self.assertEqual(weights['TEST01'], 0)

    def test_frozen_position_immutable_for_all_priorities(self):
        p = account()['positions'][0]
        p['judge_frozen'] = True
        orders, weights, _, _ = plan(p, force_exit_codes=['TEST01'],
                                    thin_codes=['TEST01'],
                                    tp_rows=[dict(code='TEST01', ret_pct=40,
                                                  tier_ret_pct=35, keep_pct=33.3)])
        self.assertEqual(orders, [])
        self.assertEqual(weights['TEST01'], .1)

    def test_frozen_position_not_sold_for_volatility(self):
        p = account()['positions'][0]
        p['judge_frozen'] = True
        orders, weights, _, _ = rb._plan(
            {'TEST01': .3}, [p], ['TEST01'], {}, {'TEST01': 50.}, True, 20000,
            stop_loss=-.2, exempt_stop={'黄金'}, rc_cap=20, hivol_cap=12,
            hivol_thr=30, tp_rows=[], thin_codes=[], force_exit_codes=[],
            vol_tgt=8., min_trade=200)
        self.assertEqual(orders, [])
        self.assertEqual(weights['TEST01'], .3)

    def build_offline(self, acc):
        with patch.object(rb.pos, 'run', return_value=daily(acc)), \
             patch.object(rb, '_series', return_value={}):
            return rb.build(quick=True)

    def test_build_uses_decimal_stop_threshold_once(self):
        res = self.build_offline(account())
        p0 = [o for o in res['accounts']['A']['orders'] if o['priority']=='P0']
        self.assertEqual(len(p0), 1)
        self.assertEqual(p0[0]['amount'], 2000)
        self.assertIn('-20%', p0[0]['reason'])

    def test_missing_history_is_unknown_not_zero_risk(self):
        res = self.build_offline(account(h=holding(ret=-5)))
        a = res['accounts']['A']
        self.assertIsNone(a['vol_pct'])
        self.assertEqual(a['deploy_orders'], [])
        self.assertFalse(a.get('risk_data_complete', True))
        self.assertIn('数据不足', rb.render(res))

    def test_brief_keeps_all_actions_with_evidence(self):
        acc = account()
        template = acc['positions'][0]
        acc['positions'] = [dict(template, code=f'TEST{i:02}', name=f'测试基金{i}')
                            for i in range(5)]
        bundle = dict(daily=daily(acc), clock=dict(now='2026-11-06 14:00',
                      weekday_cn='周五', markets={'A股':'盘中','美股':'休市'}), market={})
        output = fund.render_brief(decision(acc), bundle)
        for i in range(5):
            self.assertIn(f'赎回 测试基金{i}', output)
        self.assertIn('2,000', output)
        self.assertIn('净值 2026-11-06', output)
        self.assertIn('-25.00%', output)
        self.assertIn('待人工核对', output)
        self.assertNotIn('成交 0.00万亿', output)

    def test_watch_respects_gold_exemption_and_actual_freeze_reason(self):
        acc = account(h=holding(snap_nav=None))
        acc['positions'].append(account(h=holding('GOLD', sector='黄金'))['positions'][0])
        buf = io.StringIO()
        with patch.object(ps, 'run', return_value=daily(acc)), patch('sys.stdout', buf):
            fund.cmd_watch(type('Args', (), {'date': None, 'top': 20})())
        output = buf.getvalue()
        self.assertIn('锚点', output)
        self.assertNotIn('QDII净值滞后', output)
        self.assertNotIn('GOLD', output)

    def test_risk_text_does_not_call_missing_data_healthy(self):
        res = self.build_offline(account(h=holding(ret=-5)))
        output = rb.render(res)
        self.assertNotIn('结构在预算内', output)
        self.assertNotIn('None%', output)
        self.assertIn('待人工核对', output)

    def test_partial_history_does_not_become_full_account_risk(self):
        acc = account(h=holding(ret=-5))
        acc['positions'].append(dict(acc['positions'][0], code='MISSING'))
        hist = {f'2026-{i//28+1:02}-{i%28+1:02}': 1+i*.001 for i in range(100)}
        with patch.object(rb.pos, 'run', return_value=daily(acc)), \
             patch.object(rb, '_series', side_effect=lambda c: hist if c=='TEST01' else {}):
            a = rb.build(quick=True)['accounts']['A']
        self.assertIsNone(a['vol_pct'])
        self.assertFalse(a['risk_data_complete'])
        self.assertEqual(a['deploy_orders'], [])

    def test_entry_cannot_authorize_buy_with_unimplemented_no_new_low_check(self):
        from fundkit import market_source as ms
        from fundkit import thesis_check as tc
        hist = [{'date': str(i), 'total_yi': 20000 if i < 18 else 1000}
                for i in range(21)]
        mkt = {'indices': {'a': [{'name': '上证指数', 'price': 3350}]}}
        with patch.object(ms, 'fetch_turnover_yoy', return_value={'daily': hist}), \
             patch.object(tc, 'collect_metrics', return_value=({'dividend_vs_ma250': -4}, {})):
            entry = fund.entry_conditions(mkt, strategy={})
        self.assertTrue(entry['technical_ready'])
        self.assertFalse(entry['first_batch_ready'])
        self.assertIn('不创新低', '；'.join(entry['blockers']))
        self.assertNotIn('可按三档分批启动', fund._one_liner({}, {}, {}, entry))

    def test_missing_prices_remain_unknown(self):
        from fundkit import market_source as ms
        from fundkit import thesis_check as tc
        with patch.object(ms, 'fetch_turnover_yoy', return_value={'daily': []}), \
             patch.object(tc, 'collect_metrics', return_value=({}, {})):
            entry = fund.entry_conditions({'indices': {'a': []}}, strategy={})
        self.assertIsNone(entry['conditions'][1]['met'])

    def test_nonempty_stale_history_blocks_risk_and_deployment(self):
        acc = account(h=holding(ret=-5))
        history = {(datetime.date(2020, 1, 1) + datetime.timedelta(days=i)).isoformat(): 1.
                   for i in range(100)}
        with patch.object(rb.pos, 'run', return_value=daily(acc)), \
             patch.object(rb, '_series', return_value=history):
            a = rb.build(quick=True)['accounts']['A']
        self.assertFalse(a['risk_data_complete'])
        self.assertIsNone(a['vol_pct'])
        self.assertEqual(a['deploy_orders'], [])
        self.assertIsNone(a['deployment']['per_batch'])
        self.assertIn('历史', str(a.get('risk_data_issues')))
        self.assertIn('2020-04-09', str(a.get('risk_data_issues')))

    def test_rolled_positions_and_cash_share_one_capital_basis(self):
        acc = account(h=holding(sector='债券', ret=0),
                      nav={'TEST01': dict(nav_acc=1.1, date='2026-11-06')})
        self.assertEqual(acc['mv_current'], 2200)
        self.assertEqual(acc['cash'], 17800)
        self.assertEqual(acc['snapshot_cash'], 18000)
        self.assertEqual(acc['total_assets'], 20000)
        self.assertAlmostEqual(sum(b['actual_pct'] for b in acc['buckets']), 100)
        history = {(datetime.date(2026, 11, 6) - datetime.timedelta(days=i)).isoformat(): 1.1
                   for i in range(100)}
        with patch.object(rb.pos, 'run', return_value=daily(acc)), \
             patch.object(rb, '_series', return_value=history):
            a = rb.build(quick=True)['accounts']['A']
        self.assertEqual(a['orders'], [])
        self.assertEqual(a['invested_pct'], 11)
        self.assertEqual(a['plan_cash_pct'], 89)
        self.assertEqual(a['deployment']['excess'], 15800)

    def test_rolled_stop_cash_conserves_fixed_capital(self):
        acc = account(nav={'TEST01': dict(nav_acc=.9, date='2026-11-06')})
        a = self.build_offline(acc)['accounts']['A']
        self.assertEqual(a['orders'][0]['amount'], 1800)
        self.assertEqual(acc['cash'] + a['sell_total'], acc['capital'])
        self.assertEqual(a['plan_cash_pct'], 100)

    def test_stop_uses_unrounded_return_at_boundary(self):
        for target, breached in [(-19.996, False), (-20.004, True), (-20., True)]:
            with self.subTest(target=target):
                ratio = (1 + target / 100) / .81
                acc = account(h=holding(ret=-19),
                              nav={'TEST01': dict(nav_acc=ratio, date='2026-11-06')})
                p = acc['positions'][0]
                self.assertEqual(ps.stop_state(p, STRATEGY['accounts']['A']['limits'])['breached'], breached)
                self.assertEqual(any(a['action'] == '赎回' for a in decision(acc)['actions']), breached)
                self.assertEqual(any(o['priority'] == 'P0' for o in plan(p)[0]), breached)

    def test_how_positive_cash_gap_means_retain_cash(self):
        acc = account()
        buf = io.StringIO()
        with patch.object(ps, 'run', return_value=daily(acc)), patch('sys.stdout', buf):
            fund.cmd_how(type('Args', (), {'date': None})())
        self.assertIn('现金差额为正表示需保留或增加现金', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
