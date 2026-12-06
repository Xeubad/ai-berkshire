"""Offline regressions for fundkit.net: explicit timeouts, retries, degraded."""
import os
import socket
import sys
import types
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'skills/fund')]
import fundkit.net as net  # noqa: E402
import fundkit.fund_source as fs  # noqa: E402
import fundkit.market_source as ms  # noqa: E402
import fundkit.news_source as ns  # noqa: E402
import fundkit.data_quality as dq  # noqa: E402


class FakeResp:
    def __init__(self, body=b'ok'):
        self.body = body
        self.sock_timeout = None
        self.status = 200
        sock = types.SimpleNamespace(settimeout=self._set)
        self.fp = types.SimpleNamespace(raw=types.SimpleNamespace(_sock=sock))

    def _set(self, value):
        self.sock_timeout = value

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def env(**kw):
    base = {'FUND_SPACE_HTTP_CONNECT_TIMEOUT': '',
            'FUND_SPACE_HTTP_READ_TIMEOUT': '',
            'FUND_SPACE_HTTP_RETRIES': '',
            'FUND_SPACE_HTTP_BACKOFF': '',
            'FUND_SPACE_SOCKET_TIMEOUT': ''}
    base.update(kw)
    return patch.dict(os.environ, base)


class NetTests(unittest.TestCase):
    def test_success_separates_connect_and_read_timeouts(self):
        resp = FakeResp(b'hello')
        with env(FUND_SPACE_HTTP_CONNECT_TIMEOUT='3',
                 FUND_SPACE_HTTP_READ_TIMEOUT='7'), \
             patch('fundkit.net.urllib.request.urlopen', return_value=resp) as m:
            out = net.fetch_text('https://example.invalid/a')
        self.assertEqual(out, 'hello')
        self.assertEqual(m.call_args.kwargs['timeout'], 3.0)
        self.assertEqual(resp.sock_timeout, 7.0)

    def test_timeout_parameter_overrides_read_only(self):
        resp = FakeResp()
        with env(FUND_SPACE_HTTP_CONNECT_TIMEOUT='3'), \
             patch('fundkit.net.urllib.request.urlopen', return_value=resp) as m:
            net.fetch_text('https://example.invalid/a', timeout=9)
        self.assertEqual(m.call_args.kwargs['timeout'], 3.0)
        self.assertEqual(resp.sock_timeout, 9.0)

    def test_retry_then_success(self):
        with env(FUND_SPACE_HTTP_RETRIES='1', FUND_SPACE_HTTP_BACKOFF='0'), \
             patch('fundkit.net.urllib.request.urlopen',
                   side_effect=[socket.timeout('boom'), FakeResp(b'data')]) as m:
            self.assertEqual(net.fetch_text('https://example.invalid/a'), 'data')
        self.assertEqual(m.call_count, 2)

    def test_exhausted_timeouts_raise_classified_http_error(self):
        with env(FUND_SPACE_HTTP_RETRIES='2', FUND_SPACE_HTTP_BACKOFF='0'), \
             patch('fundkit.net.urllib.request.urlopen',
                   side_effect=socket.timeout('timed out')) as m:
            with self.assertRaises(net.HttpError) as ctx:
                net.fetch_text('https://example.invalid/a')
        err = ctx.exception
        self.assertEqual(err.kind, 'timeout')
        self.assertEqual(err.attempts, 3)
        self.assertEqual(m.call_count, 3)
        self.assertIn('timeout', str(err))
        self.assertIn('3 次尝试', str(err))

    def test_http_404_is_not_retried(self):
        err404 = urllib.error.HTTPError('https://example.invalid/a', 404,
                                        'Not Found', {}, None)
        with env(FUND_SPACE_HTTP_RETRIES='2', FUND_SPACE_HTTP_BACKOFF='0'), \
             patch('fundkit.net.urllib.request.urlopen',
                   side_effect=err404) as m:
            with self.assertRaises(net.HttpError) as ctx:
                net.fetch_text('https://example.invalid/a')
        self.assertEqual(ctx.exception.kind, 'http')
        self.assertEqual(ctx.exception.attempts, 1)
        self.assertEqual(m.call_count, 1)

    def test_http_503_is_retried(self):
        err503 = urllib.error.HTTPError('https://example.invalid/a', 503,
                                        'Busy', {}, None)
        with env(FUND_SPACE_HTTP_RETRIES='1', FUND_SPACE_HTTP_BACKOFF='0'), \
             patch('fundkit.net.urllib.request.urlopen',
                   side_effect=err503) as m:
            with self.assertRaises(net.HttpError) as ctx:
                net.fetch_text('https://example.invalid/a')
        self.assertEqual(ctx.exception.kind, 'http')
        self.assertEqual(m.call_count, 2)

    def test_config_invalid_env_falls_back(self):
        with env(FUND_SPACE_HTTP_READ_TIMEOUT='abc',
                 FUND_SPACE_HTTP_RETRIES='-1'):
            cfg = net.config()
        self.assertEqual(cfg['read'], net.DEFAULTS['read'])
        self.assertEqual(cfg['retries'], net.DEFAULTS['retries'])

    def test_read_timeout_socket_missing_is_safe(self):
        self.assertFalse(net._set_read_timeout(object(), 5))


class WrapperTests(unittest.TestCase):
    def test_fund_source_maps_attempts(self):
        with patch('fundkit.net.fetch_text', return_value='x') as m:
            fs.http_get('https://example.invalid/a')
        self.assertEqual(m.call_args.kwargs['retries'], fs.RATE_LIMIT['retry'] - 1)

    def test_market_source_maps_attempts_and_timeout(self):
        with patch('fundkit.net.fetch_text', return_value='x') as m:
            ms._get('https://example.invalid/a', timeout=12, retry=2)
        self.assertEqual(m.call_args.kwargs['retries'], 1)
        self.assertEqual(m.call_args.kwargs['timeout'], 12)

    def test_news_source_maps_attempts(self):
        with patch('fundkit.net.fetch_text', return_value='x') as m:
            ns.http_get('https://example.invalid/a')
        self.assertEqual(m.call_args.kwargs['retries'], 1)
        self.assertEqual(m.call_args.kwargs['timeout'], 15)


class DegradedReportingTests(unittest.TestCase):
    def test_data_quality_marks_batch_net_failure(self):
        boom = net.HttpError('https://example.invalid/a', 'timeout', 3,
                             socket.timeout('timed out'), 5, 20)
        with patch('fundkit.data_quality.fs.fetch_batch_nav', side_effect=boom):
            res = dq.assess(codes=['F1'], reference_date='2026-12-04',
                            history=lambda c, refresh=False: {'series': []})
        self.assertEqual(res['status'], 'warn')
        degraded = res['summary']['degraded']
        self.assertTrue(degraded)
        self.assertIn('批量净值源不可用', degraded[0])
        self.assertIn('timeout', degraded[0])


if __name__ == '__main__':
    unittest.main()
