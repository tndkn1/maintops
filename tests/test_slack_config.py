import contextlib
import datetime as dt
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from maintops import cli, config, fetch, slack
from maintops.store import Latest, Pending

T = dt.datetime(2026, 12, 30, 4, 0, tzinfo=dt.timezone.utc)


def item(i, title="システム保守作業のお知らせ", kind="new", url=None):
    return Pending(
        "egov",
        f"k{i}",
        url if url is not None else f"https://shinsei.e-gov.go.jp/n/{i}.html",
        title,
        "2026-12-30",
        kind,
        "",
    )


class SlackTest(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(slack.classify("電子署名時にエラーが発生する事象について（解消済み）"), "resolved")
        self.assertEqual(slack.classify("マイナポータルAPI 緊急メンテナンス"), "incident")
        self.assertEqual(slack.classify("システム保守作業のお知らせ"), "maintenance")
        self.assertEqual(slack.classify("電子申請の再開時期は未定です"), "info")

    def test_chunks_stay_under_block_limit(self):
        ps = slack.build_payloads([item(i) for i in range(45)], {"egov": "e-Gov"}, T, per_message=20)
        self.assertEqual(len(ps), 3)
        for p in ps:
            self.assertLessEqual(len(p["blocks"]), 50)
        self.assertIn("(1/3)", ps[0]["blocks"][0]["text"]["text"])

    def test_escape_and_unsafe_url(self):
        p = slack.build_payloads([item(1, title="<!channel> & <b>"), item(2, url="javascript:alert(1)")], {}, T)[0]
        s = json.dumps(p, ensure_ascii=False)
        self.assertIn("&lt;!channel&gt; &amp; &lt;b&gt;", s)
        self.assertNotIn("<!channel>", s)
        self.assertNotIn("javascript:", s)

    def test_summary_is_escaped_and_within_limits(self):
        items = [Latest("https://x/" + "u" * 1500, "<!channel>" + "&" * 400, "2026-12-30")] * 3
        p = slack.build_summary_payload([slack.SummarySource("a", items)] * 60, T)
        self.assertLessEqual(len(p["blocks"]), 50)
        for b in p["blocks"]:
            if "text" in b:
                self.assertLessEqual(len(b["text"]["text"]), 3000)
        self.assertNotIn("<!channel>", json.dumps(p))

    def test_mention_only_for_incidents_by_default(self):
        maint = slack.build_payloads([item(1)], {}, T, mention="<!here>", mention_on=["incident"])[0]
        self.assertNotIn("<!here>", maint["blocks"][0]["text"]["text"])
        inc = slack.build_payloads(
            [item(1, title="障害の発生について")], {}, T, mention="<!here>", mention_on=["incident"]
        )[0]
        self.assertTrue(inc["blocks"][0]["text"]["text"].startswith("<!here>"))

    def test_webhook_only_from_env(self):
        os.environ["MAINTOPS_TEST_HOOK"] = "https://example.com/hook"
        with self.assertRaises(slack.SlackError):
            slack.webhook_from_env("MAINTOPS_TEST_HOOK")
        os.environ["MAINTOPS_TEST_HOOK"] = "https://hooks.slack.com/services/T000/B000/XXXX"
        self.assertTrue(slack.webhook_from_env("MAINTOPS_TEST_HOOK").startswith("https://hooks.slack.com/"))
        del os.environ["MAINTOPS_TEST_HOOK"]


class ConfigTest(unittest.TestCase):
    def write(self, data):
        f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(data, f)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_defaults_valid(self):
        config.validate(config.DEFAULTS)

    def test_reject_webhook_in_config(self):
        with self.assertRaises(config.ConfigError):
            config.load(self.write({"slack": {"webhook_url": "https://hooks.slack.com/services/x"}}))

    def test_reject_http_and_bad_regex(self):
        with self.assertRaises(config.ConfigError):
            config.load(self.write({"sources": [{"name": "a", "type": "rss", "url": "http://x"}]}))
        with self.assertRaises(config.ConfigError):
            config.load(self.write({"sources": [{"name": "a", "type": "rss", "url": "https://x", "include": ["("]}]}))

    def test_example_config_loads(self):
        here = os.path.dirname(__file__)
        cfg = config.load(os.path.join(here, "..", "config", "maintops.example.json"))
        self.assertTrue(cfg["sources"])

    def test_daily_summary_settings(self):
        self.assertEqual(config.load(self.write({}))["daily_summary"], {"enabled": True, "hour": 9})
        cfg = config.load(self.write({"daily_summary": {"hour": 0}}))
        self.assertEqual(cfg["daily_summary"], {"enabled": True, "hour": 0})
        for bad in ({"hour": 24}, {"hour": -1}, {"hour": "9"}, {"hour": True}, {"enabled": 1}, None, False):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.load(self.write({"daily_summary": bad}))

    def enabled(self, cfg):
        return [s["name"] for s in cfg["sources"] if s.get("enabled", True)]

    def test_egov_maintenance_is_off_by_default(self):
        # 利用規約で認められるか分からないので、明示したときだけ取りに行く (ADR 0003)
        self.assertEqual(self.enabled(config.load(self.write({}))), ["egov", "mynaportal", "digital"])

    def test_enable_sources_turns_it_on(self):
        cfg = config.load(self.write({"enable_sources": ["egov-maintenance"]}))
        self.assertIn("egov-maintenance", self.enabled(cfg))
        self.assertNotIn("egov-maintenance", self.enabled(config.load(self.write({}))))

    def test_reject_bad_enable_sources(self):
        for bad in (["egov-maintenence"], "egov-maintenance", [1], None):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.load(self.write({"enable_sources": bad}))

    def checked(self, *names):
        """check が取りに行った URL。"""
        urls = []

        def fake(url, **kw):
            urls.append(url)
            raise fetch.FetchError("試験")

        path = self.write({"secrets_file": ""})
        with mock.patch.object(fetch, "fetch", fake), contextlib.redirect_stdout(io.StringIO()):
            cli.main(["-c", path, "check", *names])
        return urls

    def test_check_skips_disabled_unless_named(self):
        url = "https://shinsei.e-gov.go.jp/contents/maintenance"
        self.assertEqual(len(self.checked()), 3)
        self.assertNotIn(url, self.checked())
        self.assertEqual(self.checked("egov-maintenance"), [url])


if __name__ == "__main__":
    unittest.main()
