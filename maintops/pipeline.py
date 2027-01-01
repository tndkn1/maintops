"""1 回分の処理: 取得 → 読み取り → 絞り込み → 状態 DB → Slack (送れたものだけ通知済み)。"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from . import fetch as fetch_mod
from . import parse, slack
from .store import Pending, Store
from .util import JST, fmt_jst, log, now, parse_iso

SUMMARY_ITEMS = 3  # 毎日のまとめに載せる、取得元ごとの件数

Fetcher = Callable[..., fetch_mod.Response]


@dataclass
class Result:
    fetched: Dict[str, int] = field(default_factory=dict)  # 取得元 → 絞り込み後の件数 (304 は -1)
    errors: Dict[str, str] = field(default_factory=dict)
    baselined: List[str] = field(default_factory=list)
    sent: List[Pending] = field(default_factory=list)
    unsent: List[Pending] = field(default_factory=list)
    notify_error: str = ""
    summary_sent: bool = False  # 毎日のまとめを送ったか
    payloads: List[Dict[str, Any]] = field(default_factory=list)  # dry-run で組んだもの

    @property
    def ok(self) -> bool:
        return not self.notify_error


def select(items: List[parse.Item], src: Dict[str, Any]) -> List[parse.Item]:
    inc = [re.compile(p) for p in src.get("include") or []]
    exc = [re.compile(p) for p in src.get("exclude") or []]
    out = []
    for it in items:
        if all(r.search(it.title) for r in inc) and not any(r.search(it.title) for r in exc):
            out.append(it)
    return out


def read_source(src: Dict[str, Any], resp: fetch_mod.Response) -> List[parse.Item]:
    if src["type"] == "rss":
        items = parse.parse_feed(resp.body, src["url"])
    else:
        items = parse.parse_html_list(resp.body, src["url"], re.compile(src["link_pattern"]), resp.charset)
    if not items:
        # 空のフィードや形の変わったページを「新着なし」と取り違えないようにする
        raise parse.ParseError("記事が一つも見つかりません (ページの形が変わった可能性があります)")
    return items


def build_summary(
    cfg: Dict[str, Any], store: Store, active: List[Dict[str, Any]], errors: Dict[str, str], t: dt.datetime
) -> Optional[Dict[str, Any]]:
    """今日 (日本時間) の分をまだ送っておらず、決めた時刻を過ぎていれば、まとめを組む。"""
    daily = cfg["daily_summary"]
    local = t.astimezone(JST)
    if not daily["enabled"] or not active or local.hour < daily["hour"]:
        return None
    if store.summary_date() == local.date().isoformat():
        return None
    rows = []
    for src in active:
        name = src["name"]
        last_ok = store.source(name).last_ok
        rows.append(
            slack.SummarySource(
                src.get("label") or name,
                store.latest(name, SUMMARY_ITEMS),
                errors.get(name, ""),
                fmt_jst(parse_iso(last_ok)) if last_ok else "",
            )
        )
    return slack.build_summary_payload(rows, t)


def run(
    cfg: Dict[str, Any],
    store: Store,
    *,
    fetcher: Fetcher = fetch_mod.fetch,
    sender: Optional[slack.Sender] = None,
    dry_run: bool = False,
    t: Optional[dt.datetime] = None,
) -> Result:
    t = t or now()
    res = Result()
    labels = {s["name"]: s.get("label") or s["name"] for s in cfg["sources"]}
    active = [s for s in cfg["sources"] if s.get("enabled", True)]
    alerts: List[Dict[str, Any]] = []
    alert_marks: List[tuple] = []
    threshold = int(cfg.get("alert_after_failures", 6))

    for src in active:
        name = src["name"]
        st = store.source(name)
        try:
            resp = fetcher(
                src["url"],
                user_agent=cfg["user_agent"],
                timeout=int(cfg["timeout"]),
                max_bytes=int(cfg["max_bytes"]),
                etag=st.etag,
                last_modified=st.last_modified,
            )
            if resp.status == 304:
                res.fetched[name] = -1
                items = None
            else:
                items = select(read_source(src, resp), src)
                res.fetched[name] = len(items)
        except (fetch_mod.FetchError, parse.ParseError) as e:
            res.errors[name] = str(e)
            n = store.fetch_failed(name, str(e))
            if isinstance(e, parse.ParseError):
                store.forget_cache(name)
            log.warning("%s: %s (連続 %d 回)", name, e, n)
            if threshold > 0 and n >= threshold and not st.alerted:
                alerts.append(slack.build_failure_payload(labels[name], str(e), n))
                alert_marks.append((name, True))
            continue

        if items is not None:
            baseline = not st.initialized
            for it in items:
                store.upsert(name, it.key, it.url, it.title, it.published, t, baseline=baseline)
            if baseline:
                store.mark_initialized(name)
                res.baselined.append(name)
                log.info("%s: 初回なので今ある %d 件を基準として登録し、通知しません", name, len(items))
            store.commit()
        store.fetch_ok(name, t, resp.etag, resp.last_modified)
        if st.alerted:
            alerts.append(slack.build_failure_payload(labels[name], "", 0, recovered=True))
            alert_marks.append((name, False))

    pending = store.pending([s["name"] for s in active])
    sc = cfg["slack"]
    payloads = slack.build_payloads(
        pending,
        labels,
        t,
        mention=sc.get("mention", ""),
        mention_on=sc.get("mention_on"),
        per_message=sc.get("max_items_per_message", 20),
    )
    per = max(1, min(int(sc.get("max_items_per_message", 20)), 24))
    chunks = [pending[i : i + per] for i in range(0, len(pending), per)]

    summary = build_summary(cfg, store, active, res.errors, t)

    if not alerts and not payloads and not summary:
        store.prune(t, int(cfg.get("keep_days", 400)))
        return res
    if dry_run or not sc.get("enabled", True):
        res.payloads = alerts + payloads + ([summary] if summary else [])
        res.unsent = pending
        return res
    if sender is None:
        try:
            sender = slack.make_sender(
                slack.webhook_from_env(sc.get("webhook_env", "SLACK_WEBHOOK_URL")), int(sc.get("timeout", 20))
            )
        except slack.SlackError as e:
            res.notify_error = str(e)
            res.unsent = pending
            return res

    for payload, (name, flag) in zip(alerts, alert_marks):
        try:
            sender(payload)
            store.set_alerted(name, flag)
        except slack.SlackError as e:
            res.notify_error = str(e)
    for payload, chunk in zip(payloads, chunks):
        try:
            sender(payload)
        except slack.SlackError as e:
            res.notify_error = str(e)
            res.unsent.extend(chunk)
            continue
        store.mark_notified(chunk, t)
        res.sent.extend(chunk)
    if summary:
        try:
            sender(summary)
            store.set_summary_date(t.astimezone(JST).date().isoformat())
            res.summary_sent = True
        except slack.SlackError as e:
            res.notify_error = str(e)
    store.prune(t, int(cfg.get("keep_days", 400)))
    return res
