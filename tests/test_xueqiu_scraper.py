#!/usr/bin/env python3
"""xueqiu_scraper.py 纯函数回归测试（完全离线，不需要 playwright / 登录态）.

覆盖：
  - is_match：大小写、中英混排、None 文本、空关键词
  - parse_ts：毫秒时间戳格式化、非法输入原样返回
  - clean：HTML 标签剥离、实体还原、数字实体丢弃
  - format_md：标题/条数/排序/转发原文/来源行
  - filter_from_cache：从全量缓存 JSON 按关键词过滤

为什么只测纯函数：抓取链路依赖 Playwright 登录态与雪球线上接口，属于人工触发；
离线可测的是"过滤与渲染"这一段，出错的也主要是这一段（关键词大小写、HTML 残留、
排序错乱会让人误读发言时间）。

运行：  python3 tests/test_xueqiu_scraper.py
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))

import xueqiu_scraper as XQ  # noqa: E402


class IsMatchTest(unittest.TestCase):
    def test_chinese_keyword(self):
        self.assertTrue(XQ.is_match('今天买了点拼多多', ['拼多多']))

    def test_english_keyword_is_case_insensitive(self):
        self.assertTrue(XQ.is_match('PDD 的 Temu 增长很快', ['pdd', 'temu']))

    def test_no_hit(self):
        self.assertFalse(XQ.is_match('茅台的分红率', ['拼多多', 'PDD']))

    def test_none_text_is_not_matched(self):
        self.assertFalse(XQ.is_match(None, ['拼多多']))

    def test_empty_keywords(self):
        self.assertFalse(XQ.is_match('任意内容', []))


class ParseTsTest(unittest.TestCase):
    def test_millisecond_timestamp(self):
        ts = 1700000000000
        expected = datetime.fromtimestamp(ts / 1000).strftime('%Y-%m-%d %H:%M')
        self.assertEqual(XQ.parse_ts(ts), expected)
        self.assertRegex(XQ.parse_ts(ts), r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$')

    def test_numeric_string(self):
        ts = 1700000000000
        self.assertEqual(XQ.parse_ts(str(ts)), XQ.parse_ts(ts))

    def test_invalid_returns_input_as_string(self):
        # 雪球偶发返回空值/脏值，不能抛异常打断整轮采集
        self.assertEqual(XQ.parse_ts('not-a-ts'), 'not-a-ts')
        self.assertEqual(XQ.parse_ts(None), 'None')


class CleanTest(unittest.TestCase):
    def test_strip_tags(self):
        self.assertEqual(XQ.clean('<p>你好<b>世界</b></p>'), '你好世界')

    def test_unescape_common_entities(self):
        self.assertEqual(XQ.clean('a&amp;b&lt;c&gt;d&nbsp;e'), 'a&b<c>d e')

    def test_drop_numeric_entities(self):
        self.assertEqual(XQ.clean('a&#123;b'), 'ab')

    def test_empty_and_none(self):
        self.assertEqual(XQ.clean(''), '')
        self.assertEqual(XQ.clean(None), '')

    def test_strip_outer_whitespace(self):
        self.assertEqual(XQ.clean('  <i>abc</i>\n\n'), 'abc')


class FormatMdTest(unittest.TestCase):
    def setUp(self):
        self.collected = {
            '2': {'id': '2', 'date': '2025-03-02 10:00', 'text': '第二条', 'url': 'https://xueqiu.com/2'},
            '1': {'id': '1', 'date': '2025-03-01 09:00', 'text': '第一条', 'url': 'https://xueqiu.com/1',
                  'title': '标题一', 'retweet_of': '别人的原帖'},
        }

    def test_header_fields(self):
        md = XQ.format_md(self.collected, 1247347556, ['拼多多', 'PDD'])
        self.assertIn('# 雪球发言整理：用户 1247347556', md)
        self.assertIn('> **收录条数**：2 条', md)
        self.assertIn('> **关键词筛选**：拼多多, PDD', md)
        self.assertIn('https://xueqiu.com/u/1247347556', md)
        self.assertRegex(md, r'> \*\*整理时间\*\*：\d{4}-\d{2}-\d{2}')

    def test_posts_sorted_by_date(self):
        md = XQ.format_md(self.collected, 1, ['x'])
        self.assertLess(md.index('第一条'), md.index('第二条'))

    def test_title_and_retweet_rendered(self):
        md = XQ.format_md(self.collected, 1, ['x'])
        self.assertIn('**【标题一】**', md)
        self.assertIn('> 转发原文：别人的原帖', md)

    def test_source_line_and_numbering(self):
        md = XQ.format_md(self.collected, 1, ['x'])
        self.assertIn('## 1. 2025-03-01 09:00', md)
        self.assertIn('## 2. 2025-03-02 10:00', md)
        self.assertIn('来源：https://xueqiu.com/1', md)

    def test_empty_collection(self):
        md = XQ.format_md({}, 1, ['x'])
        self.assertIn('> **收录条数**：0 条', md)


class FilterFromCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, 'cache.json')
        posts = [
            {'id': 'a', 'title': '', 'text': '拼多多这个季度不错'},
            {'id': 'b', 'title': 'PDD 财报', 'text': '利润超预期'},
            {'id': 'c', 'title': '', 'text': '今天打高尔夫'},
        ]
        with open(self.cache, 'w', encoding='utf-8') as f:
            json.dump(posts, f, ensure_ascii=False)

    def test_filters_on_title_and_text(self):
        got = XQ.filter_from_cache(self.cache, ['拼多多', 'pdd'], 1)
        self.assertEqual(sorted(got), ['a', 'b'])
        self.assertEqual(got['a']['text'], '拼多多这个季度不错')

    def test_no_hit_returns_empty(self):
        self.assertEqual(XQ.filter_from_cache(self.cache, ['茅台'], 1), {})


if __name__ == '__main__':
    unittest.main()
