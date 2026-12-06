"""Offline regressions for fundkit.data_quality; all values synthetic."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'skills/fund')]
import fundkit.data_quality as dq


def row(acc=1.0, unit=1.0, date='2026-12-03', chg=0.5):
    return {'nav_acc': acc, 'nav_unit': unit, 'date': date, 'chg': chg}


def hist(date='2026-12-03', value=1.0, chg=None):
    return {'series': [[date, value]], 'chg': chg or {}}


def assess(batch, history=None, reference='2026-12-04', **kw):
    return dq.assess(codes=list(batch.keys()), reference_date=reference,
                     batch=batch, history=history or (lambda c, refresh=False: hist()), **kw)


class DataQualityTests(unittest.TestCase):
    def test_two_sources_agree_is_ok(self):
        res = assess({'F1': row()})
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['summary'], {
            'funds': 1, 'ok': 1, 'warn': 0, 'freeze': 0,
            'warn_codes': [], 'frozen_codes': [], 'degraded': [],
        })
        self.assertEqual(res['reference_date'], '2026-12-04')
        self.assertEqual(res['schema_version'], 1)

    def test_cross_source_warn_then_freeze(self):
        warn = assess({'F1': row(acc=1.0)}, history=lambda c, refresh=False: hist(value=1.008))
        self.assertEqual(warn['status'], 'warn')
        self.assertEqual(warn['summary']['warn_codes'], ['F1'])
        self.assertAlmostEqual(warn['funds'][0]['checks']['cross_source']['diff_pct'], 0.8, places=3)

        froze = assess({'F1': row(acc=1.0)}, history=lambda c, refresh=False: hist(value=1.03))
        self.assertEqual(froze['status'], 'freeze')
        self.assertEqual(froze['summary']['frozen_codes'], ['F1'])
        self.assertIn('偏差', froze['funds'][0]['freeze_reasons'][0])

    def test_cumulative_below_unit_freezes(self):
        res = assess({'F1': row(acc=1.0, unit=1.01)})
        self.assertEqual(res['status'], 'freeze')
        self.assertIn('累计净值', res['funds'][0]['freeze_reasons'][0])

    def test_daily_move_outlier_warn_and_freeze(self):
        warn = assess({'F1': row(chg=15.0)})
        self.assertEqual(warn['status'], 'warn')
        self.assertEqual(warn['funds'][0]['checks']['daily_move']['status'], 'warn')

        froze = assess({'F1': row(chg=-26.0)})
        self.assertEqual(froze['status'], 'freeze')
        self.assertEqual(froze['funds'][0]['checks']['daily_move']['status'], 'freeze')

    def test_staleness_normal_and_qdii_thresholds(self):
        fresh = assess({'F1': row(date='2026-12-03')}, reference='2026-12-04')
        self.assertEqual(fresh['funds'][0]['checks']['staleness']['status'], 'ok')

        weekend = assess({'F1': row(date='2026-12-01')}, reference='2026-12-04')
        self.assertEqual(weekend['funds'][0]['checks']['staleness']['status'], 'ok')

        stale = assess({'F1': row(date='2026-11-29')}, reference='2026-12-04')
        self.assertEqual(stale['funds'][0]['checks']['staleness']['status'], 'warn')

        very_stale = assess({'F1': row(date='2026-11-20')}, reference='2026-12-04')
        self.assertEqual(very_stale['status'], 'freeze')
        self.assertIn('落后', very_stale['funds'][0]['freeze_reasons'][0])

        future = assess({'F1': row(date='2026-12-06')}, reference='2026-12-04')
        self.assertEqual(future['funds'][0]['checks']['staleness']['status'], 'warn')
        self.assertIn('晚于参考日', future['funds'][0]['checks']['staleness']['reason'])

        qdii = dq.assess(codes=['F1'], positions=[
            {'code': 'F1', 'name': '测试QDII', 'is_qdii': True}],
            reference_date='2026-12-04', batch={'F1': row(date='2026-12-01')},
            history=lambda c, refresh=False: hist(value=1.0))
        self.assertEqual(qdii['funds'][0]['checks']['staleness']['status'], 'ok')

    def test_history_behind_batch_is_warn_not_freeze(self):
        res = assess({'F1': row(date='2026-12-03')},
                     history=lambda c, refresh=False: hist(date='2026-12-02'))
        self.assertEqual(res['status'], 'warn')
        self.assertIn('落后批量源', res['funds'][0]['checks']['cross_source']['reason'])

    def test_history_source_down_degrades_without_freeze(self):
        def boom(code, refresh=False):
            raise RuntimeError('proxy down')
        res = assess({'F1': row()}, history=boom)
        self.assertEqual(res['status'], 'warn')
        self.assertTrue(res['summary']['degraded'])
        self.assertIn('历史净值源不可用', res['summary']['degraded'][0])

    def test_batch_source_down_is_warn_for_all(self):
        with patch.object(dq.fs, 'fetch_batch_nav', side_effect=RuntimeError('down')):
            res = dq.assess(codes=['F1'], reference_date='2026-12-04',
                            history=lambda c, refresh=False: hist())
        self.assertEqual(res['status'], 'warn')
        self.assertFalse(res['summary']['frozen_codes'])
        self.assertIn('批量净值源不可用', res['summary']['degraded'][0])

    def test_missing_code_in_successful_batch_freezes(self):
        res2 = dq.assess(codes=['F1'], reference_date='2026-12-04', batch={'F2': row()},
                         history=lambda c, refresh=False: hist())
        self.assertEqual(res2['status'], 'freeze')
        self.assertEqual(res2['summary']['frozen_codes'], ['F1'])
        self.assertIn('未返回', res2['funds'][0]['freeze_reasons'][0])

    def test_move_consistency_gap_warns(self):
        res = assess({'F1': row(chg=1.0)},
                     history=lambda c, refresh=False: hist(value=1.0,
                                                          chg={'2026-12-03': 3.5}))
        self.assertEqual(res['status'], 'warn')
        self.assertEqual(res['funds'][0]['checks']['move_consistency']['status'], 'warn')

    def test_counts_and_worst_status_aggregate(self):
        batch = {'OK': row(), 'WARN': row(acc=1.0), 'BAD': row(acc=1.0)}
        hist_map = {'OK': hist(value=1.0), 'WARN': hist(value=1.01), 'BAD': hist(value=1.05)}

        def h(code, refresh=False):
            return hist_map[code]
        res = dq.assess(codes=['OK', 'WARN', 'BAD'], reference_date='2026-12-04',
                        batch=batch, history=h)
        self.assertEqual(res['status'], 'freeze')
        self.assertEqual((res['summary']['ok'], res['summary']['warn'],
                          res['summary']['freeze']), (1, 1, 1))
        self.assertEqual(res['summary']['frozen_codes'], ['BAD'])

    def test_render_mentions_non_ok_funds_and_is_stable(self):
        res = assess({'F1': row(acc=1.0)}, history=lambda c, refresh=False: hist(value=1.05))
        text = dq.render(res)
        self.assertIn('FREEZE', text)
        self.assertIn('F1', text)
        self.assertIn('参考日 2026-12-04', text)

    def test_empty_input_is_ok(self):
        res = dq.assess(codes=[], batch={}, history=lambda c, refresh=False: hist())
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['summary']['funds'], 0)


if __name__ == '__main__':
    unittest.main()
