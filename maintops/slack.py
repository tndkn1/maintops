"""Slack Incoming Webhook (Block Kit)。Webhook の URL は環境変数から読む。"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from .store import Latest, Pending
from .util import fmt_jst

INCIDENT = re.compile(r"障害|不具合|エラー|事象|つながりにく|繋がりにく|遅延|不正アクセス|緊急")
RESOLVED = re.compile(r"解消|復旧しました|復旧のお知らせ|復旧済|再開しました|再開のお知らせ")
MAINT = re.compile(r"メンテナンス|保守|停止|休止|利用制限|利用できな|ご利用いただけな")

WEBHOOK_RE = re.compile(r"^https://hooks\.slack\.com/(services|workflows|triggers)/[A-Za-z0-9/_-]+$")


class SlackError(Exception):
    pass


def classify(title: str) -> str:
    """題名から種類を決める: resolved (解消・復旧) > incident (障害) > maintenance > info。"""
    if RESOLVED.search(title):
        return "resolved"
    if INCIDENT.search(title):
        return "incident"
    if MAINT.search(title):
        return "maintenance"
    return "info"


ICON = {
    "incident": ":rotating_light:",
    "maintenance": ":wrench:",
    "resolved": ":white_check_mark:",
    "info": ":information_source:",
}
KIND_LABEL = {"new": "新着", "update": "更新"}


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _link(url: str, title: str) -> str:
    t = esc(title)
    if url and url.startswith("https://") and not re.search(r"[\s<>|]", url):
        return f"<{url}|{t}>"
    return t


def build_payloads(
    items: List[Pending],
    labels: Dict[str, str],
    t: dt.datetime,
    *,
    mention: str = "",
    mention_on: Optional[List[str]] = None,
    per_message: int = 20,
) -> List[Dict[str, Any]]:
    """通知を Slack のペイロードに組む。1 通あたり per_message 件 (Block は 50 個まで)。"""
    per_message = max(1, min(int(per_message), 24))
    mention_on = mention_on or []
    out = []
    for i in range(0, len(items), per_message):
        chunk = items[i : i + per_message]
        kinds = [classify(p.title) for p in chunk]
        want_mention = bool(mention) and (
            ("any" in mention_on)
            or any(k in mention_on for k in kinds)
            or ("new" in mention_on and any(p.kind == "new" for p in chunk))
        )
        head = f"e-Gov・マイナポータルなどのお知らせ {len(items)}件"
        if len(items) > per_message:
            head += f" ({i // per_message + 1}/{(len(items) + per_message - 1) // per_message})"
        blocks: List[Dict[str, Any]] = [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": (f"{mention} " if want_mention else "") + f"*{esc(head)}*"},
            }
        ]
        for p, k in zip(chunk, kinds):
            label = labels.get(p.source, p.source)
            line = f"{ICON[k]} *{esc(label)}* ({KIND_LABEL[p.kind]})\n{_link(p.url, p.title)}"
            if p.kind == "update" and p.prev_title and p.prev_title != p.title:
                line += f"\n前の題名: {esc(p.prev_title)}"
            ctx = f"掲載 {p.published}・検知 {fmt_jst(t)}" if p.published else f"検知 {fmt_jst(t)}"
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": line[:2900]}})
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": ctx}]})
        fallback = esc(head + ": " + " / ".join(p.title for p in chunk[:3]))
        out.append({"text": fallback[:300], "blocks": blocks})
    return out


@dataclass
class SummarySource:
    label: str
    items: List[Latest]
    error: str = ""  # この回に取得できなかったときの理由
    last_ok: str = ""  # 最後に取得できた時刻 (表示用)


def build_summary_payload(sources: List[SummarySource], t: dt.datetime) -> Dict[str, Any]:
    """毎日のまとめ。変更の有無によらず送るので、メンションは付けない。"""
    head = "最新のお知らせ (1 日 1 回のまとめ)"
    blocks: List[Dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{head}*"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"確認 {fmt_jst(t)}"}]},
    ]
    for s in sources:
        text = f"*{esc(s.label)}*"
        if s.error:
            text += f"\n:warning: 今回は取得できませんでした ({esc(s.error[:200])})。最後に取得できたのは {s.last_ok or '不明'}"
        if not s.items:
            text += "\n対象のお知らせはありません" if not s.error else ""
        for it in s.items:
            line = f"\n{ICON[classify(it.title)]} {it.published} {_link(it.url, it.title[:200])}"
            # リンクの途中で切らないよう、Slack の上限 (3000 字) を超える行は丸ごと落とす
            if len(text) + len(line) <= 2900:
                text += line
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text}})
    return {"text": head, "blocks": blocks[:50]}


def build_failure_payload(label: str, error: str, failures: int, recovered: bool = False) -> Dict[str, Any]:
    if recovered:
        text = f":large_green_circle: *{esc(label)}* をまた取得できるようになりました"
    else:
        text = (
            f":warning: *{esc(label)}* を {failures} 回続けて取得できていません ({esc(error)[:200]})。"
            "このあいだのお知らせは届いていない可能性があります"
        )
    return {
        "text": re.sub(r"[*:]", "", text)[:300],
        "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": text}}],
    }


Sender = Callable[[Dict[str, Any]], None]


def webhook_from_env(env_name: str) -> str:
    url = os.environ.get(env_name, "").strip()
    if not url:
        raise SlackError(f"環境変数 {env_name} に Slack の Webhook URL がありません")
    if not WEBHOOK_RE.match(url):
        raise SlackError(f"{env_name} が Slack の Webhook URL の形ではありません")
    return url


def make_sender(url: str, timeout: int = 20) -> Sender:
    def send(payload: Dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method="POST", headers={"Content-Type": "application/json; charset=utf-8"}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read(2000).decode("utf-8", "replace")
                if r.status != 200 or body.strip() not in ("ok", ""):
                    raise SlackError(f"Slack が受け付けませんでした (HTTP {r.status})")
        except urllib.error.HTTPError as e:
            # 応答本文に URL の一部が出ることはないが、念のため本文は載せない
            raise SlackError(f"Slack が受け付けませんでした (HTTP {e.code})") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise SlackError("Slack に接続できませんでした") from e

    return send
