import copy
import datetime as dt
import os
import unittest

from maintops import config, fetch, pipeline, slack
from maintops.store import Store
from maintops.util import JST

FX = os.path.join(os.path.dirname(__file__), "fixtures")
T0 = dt.datetime(2026, 12, 30, 4, 0, tzinfo=dt.timezone.utc)


def fx(name):
    with open(os.path.join(FX, name), "rb") as f:
        return f.read()


class FakeWeb:
    """URL ごとに本文 (bytes)・304・例外を返す。送られた条件付きヘッダも覚える。"""

    def __init__(self, pages):
        self.pages = dict(pages)
        self.calls = []

    def __call__(self, url, *, user_agent, timeout, max_bytes, etag="", last_modified=""):
        self.calls.append((url, etag))
        v = self.pages[url]
        if isinstance(v, Exception):
            raise v
        if v == 304:
            return fetch.Response(status=304, etag=etag)
        return fetch.Response(status=200, body=v, etag='"e1"')


class FakeSlack:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def __call__(self, payload):
        if self.fail:
            raise slack.SlackError("HTTP 500")
        self.sent.append(payload)


def text_of(payloads):
    return "\n".join(
        b["text"]["text"] if "text" in b else b["elements"][0]["text"] for p in payloads for b in p["blocks"]
    )


class PipelineTestBase(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(config.DEFAULTS)
        self.cfg["sources"] = [s for s in self.cfg["sources"] if s["name"] in ("egov", "mynaportal")]
        self.egov = self.cfg["sources"][0]["url"]
        self.myna = self.cfg["sources"][1]["url"]
        self.web = FakeWeb({self.egov: fx("egov_info.xml"), self.myna: fx("mynaportal_list.html")})
        self.store = Store(":memory:")
        self.cfg["daily_summary"]["enabled"] = False  # まとめは SummaryTest で試す

    def tearDown(self):
        self.store.close()

    def run_once(self, sender, t=T0, **kw):
        return pipeline.run(self.cfg, self.store, fetcher=self.web, sender=sender, t=t, **kw)


class PipelineTest(PipelineTestBase):
    def test_first_run_is_baseline_only(self):
        s = FakeSlack()
        res = self.run_once(s)
        self.assertEqual(sorted(res.baselined), ["egov", "mynaportal"])
        self.assertEqual(s.sent, [])
        # 絞り込み: e-Gov は「受付を開始しました」を落とす、マイナポータルは計画停止の 1 件だけ
        self.assertEqual(res.fetched, {"egov": 5, "mynaportal": 1})

    def test_new_item_then_no_repeat(self):
        s = FakeSlack()
        self.run_once(s)
        new = (
            "<item><title>e-Gov : 電子申請の障害について</title>"
            "<link>https://shinsei.e-gov.go.jp/contents/news/new_1.html</link>"
            "<pubDate>Wed, 30 Dec 2026 01:00:00 +0000</pubDate></item><item>"
        )
        body = fx("egov_info.xml").replace(b"<item>", new.encode(), 1)
        self.web.pages[self.egov] = body
        self.run_once(s)
        self.assertEqual(len(s.sent), 1)
        t = text_of(s.sent)
        self.assertIn("電子申請の障害について", t)
        self.assertIn(":rotating_light:", t)
        self.assertIn("(新着)", t)
        self.assertIn("<https://shinsei.e-gov.go.jp/contents/news/new_1.html|", t)
        self.assertIn("2026-12-30 13:00 JST", t)
        self.run_once(s)
        self.assertEqual(len(s.sent), 1)  # 同じものは二度送らない

    def test_title_update_is_notified_as_update(self):
        s = FakeSlack()
        self.run_once(s)
        old = "GビズIDのメンテナンスのお知らせ（2026年12月28日（月）18時00分 ～ 2027年1月4日（月）9時00分頃）"
        self.web.pages[self.egov] = fx("egov_info.xml").replace(old.encode(), (old + "【12/28更新】").encode())
        self.run_once(s)
        self.assertEqual(len(s.sent), 1)
        t = text_of(s.sent)
        self.assertIn("(更新)", t)
        self.assertIn("【12/28更新】", t)
        self.assertIn("前の題名", t)

    def test_slack_failure_keeps_pending_and_retries(self):
        self.run_once(FakeSlack())
        self.web.pages[self.myna] = fx("mynaportal_list.html").replace(
            b'<ul class="news-list">',
            '<ul class="news-list"><li>2026年12月30日<a href="/mynaportal/news/abc123">マイナポータルの障害について</a></li>'.encode(),
        )
        res = self.run_once(FakeSlack(fail=True))
        self.assertFalse(res.ok)
        self.assertEqual(len(res.unsent), 1)
        ok = FakeSlack()
        res = self.run_once(ok, t=T0 + dt.timedelta(minutes=10))
        self.assertEqual(len(ok.sent), 1)
        self.assertEqual(self.store.pending(), [])

    def test_304_and_conditional_get(self):
        self.run_once(FakeSlack())
        self.web.pages[self.egov] = 304
        res = self.run_once(FakeSlack())
        self.assertEqual(res.fetched["egov"], -1)
        self.assertIn((self.egov, '"e1"'), self.web.calls)

    def test_empty_or_changed_page_is_error_not_silence(self):
        self.run_once(FakeSlack())
        self.web.pages[self.myna] = b"<html><body>maintenance</body></html>"
        res = self.run_once(FakeSlack())
        self.assertIn("mynaportal", res.errors)
        self.assertEqual(self.store.source("mynaportal").etag, "")

    def test_failure_alert_once_and_recovery(self):
        self.cfg["alert_after_failures"] = 2
        self.run_once(FakeSlack())
        self.web.pages[self.egov] = fetch.FetchError("HTTP 403")
        s = FakeSlack()
        for i in range(4):
            self.run_once(s, t=T0 + dt.timedelta(minutes=10 * (i + 1)))
        self.assertEqual(len(s.sent), 1)
        self.assertIn("2 回続けて取得できていません", text_of(s.sent))
        self.web.pages[self.egov] = fx("egov_info.xml")
        self.run_once(s, t=T0 + dt.timedelta(hours=2))
        self.assertEqual(len(s.sent), 2)
        self.assertIn("また取得できるようになりました", text_of(s.sent[1:]))

    def test_dry_run_sends_nothing(self):
        self.run_once(FakeSlack())
        self.store.db.execute("UPDATE items SET notified_title=NULL WHERE source='egov'")
        self.store.commit()
        res = pipeline.run(self.cfg, self.store, fetcher=self.web, sender=None, t=T0, dry_run=True)
        self.assertEqual(len(res.unsent), 5)
        self.assertEqual(len(res.payloads), 1)
        self.assertEqual(len(self.store.pending()), 5)

    def test_nothing_to_send_needs_no_webhook(self):
        os.environ.pop("SLACK_WEBHOOK_URL", None)
        res = pipeline.run(self.cfg, self.store, fetcher=self.web, sender=None, t=T0)
        self.assertTrue(res.ok)

    def test_missing_webhook_env_is_reported(self):
        self.run_once(FakeSlack())
        self.store.db.execute("UPDATE items SET notified_title=NULL")
        self.store.commit()
        os.environ.pop("SLACK_WEBHOOK_URL", None)
        res = pipeline.run(self.cfg, self.store, fetcher=self.web, sender=None, t=T0)
        self.assertIn("SLACK_WEBHOOK_URL", res.notify_error)
        self.assertEqual(len(self.store.pending()), 6)


class SummaryTest(PipelineTestBase):
    """毎日のまとめ (ADR 0007)。T0 は 13:00 JST。"""

    def setUp(self):
        super().setUp()
        self.cfg["daily_summary"] = {"enabled": True, "hour": 9}

    def at(self, day, hour, minute=0):
        return dt.datetime(2026, 12, day, hour, minute, tzinfo=JST)

    def test_sent_once_a_day_without_changes(self):
        s = FakeSlack()
        self.assertTrue(self.run_once(s, t=self.at(29, 10)).summary_sent)
        self.web.pages = {self.egov: 304, self.myna: 304}
        for hour in range(11, 24):
            self.run_once(s, t=self.at(29, hour))
        for hour in range(0, 9):
            self.run_once(s, t=self.at(30, hour))
        self.assertEqual(len(s.sent), 1)
        self.assertFalse(self.run_once(s, t=self.at(30, 8, 59)).summary_sent)
        self.assertTrue(self.run_once(s, t=self.at(30, 9)).summary_sent)
        self.assertFalse(self.run_once(s, t=self.at(30, 10)).summary_sent)
        self.assertEqual(len(s.sent), 2)
        t = text_of(s.sent[1:])
        self.assertIn("1 日 1 回のまとめ", t)
        self.assertIn("2026-12-28 <https://services.digital.go.jp/mynaportal/news/", t)
        # 取得元ごとに 3 件まで (egov 3 + mynaportal 1)
        self.assertEqual(t.count("<https://"), 4)

    def test_slack_failure_is_retried_next_run(self):
        res = self.run_once(FakeSlack(fail=True))
        self.assertFalse(res.ok)
        self.assertFalse(res.summary_sent)
        s = FakeSlack()
        self.assertTrue(self.run_once(s, t=T0 + dt.timedelta(hours=1)).summary_sent)
        self.assertEqual(len(s.sent), 1)

    def test_dry_run_does_not_use_up_the_day(self):
        res = self.run_once(None, dry_run=True)
        self.assertEqual(len(res.payloads), 1)
        self.assertTrue(self.run_once(FakeSlack()).summary_sent)

    def test_new_items_are_still_sent_separately(self):
        self.run_once(FakeSlack())
        self.store.db.execute("UPDATE items SET notified_title=NULL WHERE source='mynaportal'")
        s = FakeSlack()
        self.run_once(s, t=T0 + dt.timedelta(days=1))
        self.assertEqual(len(s.sent), 2)
        self.assertIn("(新着)", text_of(s.sent[:1]))
        self.assertIn("まとめ", text_of(s.sent[1:]))

    def test_fetch_error_is_shown_with_last_known_items(self):
        self.run_once(FakeSlack())
        self.web.pages[self.myna] = fetch.FetchError("HTTP 503")
        s = FakeSlack()
        self.run_once(s, t=T0 + dt.timedelta(days=1))
        t = text_of(s.sent)
        self.assertIn("HTTP 503", t)
        self.assertIn("最後に取得できたのは 2026-12-30 13:00 JST", t)
        self.assertIn("計画停止", t)

    def test_items_gone_from_the_list_are_left_out(self):
        self.run_once(FakeSlack())
        self.store.upsert("egov", "old", "https://x/old", "消えた障害", "2099-01-01", T0 - dt.timedelta(days=1), True)
        s = FakeSlack()
        self.run_once(s, t=T0 + dt.timedelta(days=1))
        self.assertNotIn("消えた障害", text_of(s.sent))


if __name__ == "__main__":
    unittest.main()
