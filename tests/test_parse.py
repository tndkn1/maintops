import os
import re
import unittest

from maintops import config, parse

FX = os.path.join(os.path.dirname(__file__), "fixtures")


def fx(name):
    with open(os.path.join(FX, name), "rb") as f:
        return f.read()


def src(name):
    return next(s for s in config.DEFAULTS["sources"] if s["name"] == name)


class FeedTest(unittest.TestCase):
    def test_egov_rss(self):
        items = parse.parse_feed(fx("egov_info.xml"), src("egov")["url"])
        self.assertEqual(len(items), 6)
        self.assertEqual(items[1].url, "https://shinsei.e-gov.go.jp/contents/news/2026-12-23t1723340900_1858.html")
        self.assertEqual(items[1].key, items[1].url)
        # 12:00 UTC は 21:00 JST なので同じ日
        self.assertEqual(items[1].published, "2026-12-23")
        self.assertTrue(items[0].title.endswith("【12/24更新】"))

    def test_digital_rss_date_in_jst(self):
        items = parse.parse_feed(fx("digital_news.xml"), "https://www.digital.go.jp/rss/news.xml")
        self.assertEqual(items[0].published, "2026-12-28")

    def test_atom(self):
        items = parse.parse_feed(fx("atom.xml"), "https://example.go.jp/feed")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://example.go.jp/n/1")
        self.assertEqual(items[0].published, "2026-12-29")  # 23:30Z は JST で翌日

    def test_not_a_feed(self):
        with self.assertRaises(parse.ParseError):
            parse.parse_feed(b"<html><body>x</body></html>", "https://x")
        with self.assertRaises(parse.ParseError):
            parse.parse_feed(b"not xml", "https://x")


class HtmlTest(unittest.TestCase):
    def myna(self, body):
        s = src("mynaportal")
        return parse.parse_html_list(body, s["url"], re.compile(s["link_pattern"]))

    def test_mynaportal_list(self):
        items = self.myna(fx("mynaportal_list.html"))
        self.assertEqual([i.published for i in items], ["2026-12-28", "2026-11-30", "2026-10-27"])
        self.assertEqual(
            items[0].url, "https://services.digital.go.jp/mynaportal/news/c5621388-33cd-4b25-9a81-9eeccc6774b1"
        )
        self.assertEqual(items[0].title, "マイナポータル及び関連サービスは年末年始に計画停止を行います")
        # パンくず・次のページ・script の中のリンクは拾わない
        self.assertEqual(len(items), 3)

    def test_mynaportal_cards_date_inside_link(self):
        items = self.myna(fx("mynaportal_cards.html"))
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].published, "2026-12-28")
        self.assertEqual(items[0].title, "マイナポータル及び関連サービスは年末年始に計画停止を行います")
        self.assertNotIn("#", items[0].url)

    def test_egov_maintenance_table(self):
        s = src("egov-maintenance")
        items = parse.parse_html_list(fx("egov_maintenance.html"), s["url"], re.compile(s["link_pattern"]))
        self.assertEqual([i.published for i in items], ["2026-12-22", "2026-11-02"])
        self.assertTrue(items[1].title.endswith("【11/5更新】"))

    def listing(self, html):
        return parse.parse_html_list(
            html.encode(), "https://example.go.jp/news", re.compile(r"^https://example\.go\.jp/news/a\d$")
        )

    def test_date_in_title_is_kept_when_date_column_exists(self):
        # 2026-12 の e-Gov の実物の形: 掲載日は別の列、題名の中に停止の期間
        s = src("egov-maintenance")
        title = "システム保守作業に伴うサービス停止について（2026年12月29日（火）20時00分 ～ 2026年12月30日（水）18時00分頃）"
        html = (
            '<table><tr><td class="egovui-date">2026年12月25日</td><td><span>e-Gov</span></td>'
            f'<td><a href="/contents/maintenance/2026-12-25t1436330900_1862.html">{title}</a></td></tr></table>'
        )
        items = parse.parse_html_list(html.encode(), s["url"], re.compile(s["link_pattern"]))
        self.assertEqual([(i.published, i.title) for i in items], [("2026-12-25", parse.norm(title))])

    def test_title_starting_with_date_is_kept_when_date_column_exists(self):
        items = self.listing('<p>2026年12月25日</p><a href="/news/a1">2026年12月29日のサービス停止について</a>')
        self.assertEqual(
            [(i.published, i.title) for i in items], [("2026-12-25", "2026年12月29日のサービス停止について")]
        )

    def test_card_title_keeps_its_own_dates(self):
        items = self.listing(
            '<a href="/news/a1"><time>2026年12月25日</time><p>停止（2026年12月29日～）のお知らせ</p></a>'
        )
        self.assertEqual(
            [(i.published, i.title) for i in items], [("2026-12-25", parse.norm("停止（2026年12月29日～）のお知らせ"))]
        )

    def test_date_after_link_with_date_in_title(self):
        items = self.listing('<a href="/news/a1">停止（2026年12月29日～）のお知らせ</a><span>2026/12/25</span>')
        self.assertEqual(
            [(i.published, i.title) for i in items], [("2026-12-25", parse.norm("停止（2026年12月29日～）のお知らせ"))]
        )

    def test_leading_date_in_plain_link_text(self):
        items = self.listing('<a href="/news/a1">2026年12月25日 停止（2026年12月29日～）のお知らせ</a>')
        self.assertEqual(
            [(i.published, i.title) for i in items], [("2026-12-25", parse.norm("停止（2026年12月29日～）のお知らせ"))]
        )

    def test_date_only_inside_title_is_not_published_date(self):
        items = self.listing('<a href="/news/a1">停止（2026年12月29日～）のお知らせ</a>')
        self.assertEqual(
            [(i.published, i.title) for i in items], [("", parse.norm("停止（2026年12月29日～）のお知らせ"))]
        )

    def test_date_after_link(self):
        items = parse.parse_html_list(
            fx("date_after.html"), "https://example.go.jp/news", re.compile(r"^https://example\.go\.jp/news/a\d$")
        )
        self.assertEqual([i.published for i in items], ["2026-12-28", "2026-12-20"])

    def test_bad_dates_ignored(self):
        self.assertIsNone(parse.find_date("2026年13月40日"))
        self.assertEqual(parse.find_date("令和8年 2026年1月4日（月）"), "2026-01-04")


if __name__ == "__main__":
    unittest.main()
