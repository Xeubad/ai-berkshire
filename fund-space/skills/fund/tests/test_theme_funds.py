"""Offline regressions for market_brief._load_theme_funds; all values synthetic."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'skills/fund')]
from fundkit import market_brief as mb


class ThemeFundsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        mb.THEME_FUNDS.clear()

    def tearDown(self):
        mb.THEME_FUNDS.clear()
        self.tmp.cleanup()

    def _env_without_pool(self):
        env = {k: v for k, v in os.environ.items()
               if k != 'FUND_SPACE_THEME_FUNDS'}
        return mock.patch.dict(os.environ, env, clear=True)

    def test_env_file_takes_precedence(self):
        p = self.home / 'pool.json'
        p.write_text(json.dumps({'半导体': [['123401', '示例半导体A']]},
                                ensure_ascii=False), encoding='utf-8')
        with mock.patch.dict(os.environ, {'FUND_SPACE_THEME_FUNDS': str(p)}):
            mb._load_theme_funds()
        self.assertEqual(mb.THEME_FUNDS['半导体'], [('123401', '示例半导体A')])

    def test_default_private_workspace_file(self):
        d = self.home / '04-研究参考'
        d.mkdir(parents=True)
        (d / '主题基金池.json').write_text(
            json.dumps({'红利': [['123402', '示例红利A']]}, ensure_ascii=False),
            encoding='utf-8')
        with self._env_without_pool(), \
             mock.patch.object(mb.paths, 'home', return_value=self.home):
            mb._load_theme_funds()
        self.assertEqual(mb.THEME_FUNDS['红利'], [('123402', '示例红利A')])

    def test_missing_and_broken_files_are_safe(self):
        with self._env_without_pool(), \
             mock.patch.object(mb.paths, 'home', return_value=self.home):
            mb._load_theme_funds()
        self.assertEqual(mb.THEME_FUNDS, {})
        bad = self.home / 'bad.json'
        bad.write_text('{oops', encoding='utf-8')
        mb._load_theme_funds(str(bad))
        self.assertEqual(mb.THEME_FUNDS, {})


if __name__ == '__main__':
    unittest.main()
