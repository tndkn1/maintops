from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from . import __version__, config, fetch, parse, pipeline, slack
from .store import Store
from .util import load_env_file, log, setup_logging


def cmd_run(cfg, args) -> int:
    store = Store(cfg["state_db"])
    try:
        res = pipeline.run(cfg, store, dry_run=args.dry_run)
    finally:
        store.close()
    for name, n in res.fetched.items():
        log.info("%s: %s", name, "変更なし (304)" if n < 0 else f"{n} 件 (絞り込み後)")
    if res.baselined:
        log.info("基準を作った取得元: %s", ", ".join(res.baselined))
    if args.dry_run:
        for p in res.payloads:
            print(json.dumps(p, ensure_ascii=False, indent=2))
        log.info("dry-run: %d 件は送らずに残しています", len(res.unsent))
        return 0
    log.info("送信 %d 件 / 未送信 %d 件", len(res.sent), len(res.unsent))
    if res.summary_sent:
        log.info("毎日のまとめを送りました")
    if res.notify_error:
        log.error("通知できませんでした: %s (次回また送ります)", res.notify_error)
        return 1
    return 2 if res.errors and not res.fetched else 0


def cmd_check(cfg, args) -> int:
    """取得して読み取った結果を表示するだけ (状態 DB は読まず書かない)。"""
    rc = 0
    for src in cfg["sources"]:
        if args.source:
            if src["name"] not in args.source:
                continue
        elif not src.get("enabled", True):
            print(f"== {src['name']} ({src.get('label', '')}) 無効なので取りに行きません")
            continue
        print(f"== {src['name']} ({src.get('label', '')}) {src['url']}")
        try:
            resp = fetch.fetch(
                src["url"], user_agent=cfg["user_agent"], timeout=int(cfg["timeout"]), max_bytes=int(cfg["max_bytes"])
            )
            items = pipeline.read_source(src, resp)
        except (fetch.FetchError, parse.ParseError) as e:
            print(f"   取得・読み取りに失敗: {e}")
            rc = 1
            continue
        picked = {id(i) for i in pipeline.select(items, src)}
        print(f"   {len(items)} 件、うち通知対象 {len(picked)} 件")
        for it in items[: args.limit]:
            mark = "*" if id(it) in picked else " "
            print(f" {mark} {it.published or '----------'}  {it.title}\n      {it.url}")
    return rc


def cmd_test_notify(cfg, args) -> int:
    try:
        url = slack.webhook_from_env(cfg["slack"].get("webhook_env", "SLACK_WEBHOOK_URL"))
        slack.make_sender(url, int(cfg["slack"].get("timeout", 20)))(
            {
                "text": "maintops の通知テストです",
                "blocks": [
                    {
                        "type": "section",
                        "text": {"type": "mrkdwn", "text": ":white_check_mark: maintops の通知テストです"},
                    }
                ],
            }
        )
    except slack.SlackError as e:
        log.error("%s", e)
        return 1
    log.info("送りました")
    return 0


def cmd_status(cfg, args) -> int:
    store = Store(cfg["state_db"])
    try:
        for src in cfg["sources"]:
            st = store.source(src["name"])
            n = store.db.execute("SELECT COUNT(*) FROM items WHERE source=?", (src["name"],)).fetchone()[0]
            print(
                f"{src['name']:<18} 基準{'あり' if st.initialized else 'なし'}  記録 {n} 件  "
                f"連続失敗 {st.failures}  {st.last_error}"
            )
        pend = store.pending()
        print(f"未送信 {len(pend)} 件")
    finally:
        store.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="maintops", description="e-Gov・マイナポータルなどのメンテナンス・障害のお知らせを Slack に知らせる"
    )
    p.add_argument("-c", "--config", help="設定ファイル (既定: $MAINTOPS_CONFIG, /etc/maintops/config.json)")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="取得して新しいお知らせを Slack に送る (タイマーから呼ぶ)")
    r.add_argument("--dry-run", action="store_true", help="送らずにペイロードを表示する (状態の基準づくりはする)")
    c = sub.add_parser("check", help="取得と読み取りだけ試す (状態を変えない)")
    c.add_argument("source", nargs="*", help="取得元の name (省略で有効なもの全部)")
    c.add_argument("--limit", type=int, default=10)
    sub.add_parser("test-notify", help="Slack に試しの 1 通を送る")
    sub.add_parser("status", help="状態 DB の中身を表示する")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.verbose)
    try:
        cfg = config.load(args.config or "")
    except (config.ConfigError, OSError, ValueError) as e:
        print(f"設定を読めません: {e}", file=sys.stderr)
        return 2
    load_env_file(cfg.get("secrets_file", ""))
    return {"run": cmd_run, "check": cmd_check, "test-notify": cmd_test_notify, "status": cmd_status}[args.cmd](
        cfg, args
    )
