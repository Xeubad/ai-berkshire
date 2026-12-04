"""Deterministic, offline market-freshness regressions (Beijing time)."""
import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fundkit.market_source as ms

BJ = ZoneInfo('Asia/Shanghai')


def instant(text):
    return dt.datetime.fromisoformat(text).replace(tzinfo=BJ)


class FreshnessTests(unittest.TestCase):
    def check_at(self, now, data):
        stamp = int(instant(data).timestamp())
        with patch.object(ms.time, 'time', return_value=instant(now).timestamp()):
            return ms._assert_fresh([{'f124': stamp}], now=instant(now)), stamp

    def test_nocache_uses_clock(self):
        with patch.object(ms.time, 'time', return_value=1234.567):
            self.assertEqual(ms._nocache('https://example.invalid/api'),
                             'https://example.invalid/api?_=1234567')
            self.assertEqual(ms._nocache('https://example.invalid/api?a=1'),
                             'https://example.invalid/api?a=1&_=1234567')

    def test_fresh_intraday(self):
        actual, expected = self.check_at('2026-11-04 14:00', '2026-11-04 13:58')
        self.assertEqual(actual, expected)

    def test_both_intraday_sessions_reject_30_minutes_old(self):
        for now, data in [('2026-11-04 10:30', '2026-11-04 10:00'),
                          ('2026-11-04 14:00', '2026-11-04 13:30')]:
            with self.subTest(now=now), self.assertRaisesRegex(RuntimeError, '滞后'):
                self.check_at(now, data)

    def test_after_close_accepts_today_final(self):
        actual, expected = self.check_at('2026-11-04 19:46', '2026-11-04 15:00')
        self.assertEqual(actual, expected)

    def test_after_close_rejects_yesterday(self):
        with self.assertRaisesRegex(RuntimeError, '交易日'):
            self.check_at('2026-11-04 19:46', '2026-11-03 15:00')

    def test_weekend_daytime_accepts_friday(self):
        actual, expected = self.check_at('2026-11-15 14:00', '2026-11-13 15:00')
        self.assertEqual(actual, expected)

    def test_monday_preopen_accepts_friday(self):
        actual, expected = self.check_at('2026-11-16 08:00', '2026-11-13 15:00')
        self.assertEqual(actual, expected)

    def test_lunch_accepts_morning_close(self):
        actual, expected = self.check_at('2026-11-04 12:30', '2026-11-04 11:30')
        self.assertEqual(actual, expected)

    def test_lunch_rejects_early_morning_snapshot(self):
        with self.assertRaisesRegex(RuntimeError, '滞后'):
            self.check_at('2026-11-04 12:30', '2026-11-04 10:00')

    def test_future_timestamp_rejected(self):
        with self.assertRaisesRegex(RuntimeError, '未来'):
            self.check_at('2026-11-04 19:00', '2026-11-05 15:00')

    def test_utc_input_uses_beijing_trading_date(self):
        utc = dt.datetime(2026, 11, 4, 1, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(ms._expected_trading_date(utc), '2026-11-03')

    def test_no_timestamp_is_unverified(self):
        self.assertIsNone(ms._assert_fresh([{'f14': 'x'}]))
        self.assertIsNone(ms._assert_fresh([]))

    def test_kline_limit_is_not_capped_at_130(self):
        rows = [{'date': str(i), 'close': i+1} for i in range(500)]
        with patch.object(ms, '_kline_em', return_value=(rows, 'fixture')) as upstream, \
             patch.object(ms, 'cache_save'):
            self.assertEqual(len(ms.fetch_kline('TEST', 500)), 500)
            upstream.assert_called_once_with('TEST', 500)

    def test_turnover_does_not_use_arbitrarily_old_cache(self):
        with patch.object(ms, '_turnover_em_pair', side_effect=RuntimeError('offline')), \
             patch.object(ms, '_turnover_tx_pair', side_effect=RuntimeError('offline')), \
             patch.object(ms, 'fetch_turnover_yoy', side_effect=RuntimeError('offline')), \
             patch.object(ms, 'cache_load', return_value=(None, None)) as cached:
            with self.assertRaisesRegex(RuntimeError, '成交额三源均失败'):
                ms.fetch_turnover()
            self.assertEqual(cached.call_count, 1)
            self.assertEqual(cached.call_args.kwargs['max_age'], 600)

    def test_turnover_rejects_stale_daily_fallback(self):
        old = {'date': '2026-11-03', 'sh_yi': 1, 'sz_yi': 1, 'total_yi': 2}
        with patch.object(ms, '_turnover_em_pair', side_effect=RuntimeError('offline')), \
             patch.object(ms, '_turnover_tx_pair', side_effect=RuntimeError('offline')), \
             patch.object(ms, 'fetch_turnover_yoy', return_value={'daily': [old]}), \
             patch.object(ms, '_expected_trading_date', return_value='2026-11-04'), \
             patch.object(ms, 'cache_load', return_value=(None, None)), \
             patch.object(ms, 'cache_save'):
            with self.assertRaisesRegex(RuntimeError, '交易日'):
                ms.fetch_turnover()


if __name__ == '__main__':
    unittest.main()
