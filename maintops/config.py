from __future__ import annotations

import copy
import json
import os
import re
from typing import Any, Dict, List

# 題名がこれに当たるものだけを通知する (メンテナンス・停止・障害・解消まわり)
MAINT_WORDS = (
    "メンテナンス|保守|停止|休止|利用制限|利用できな|ご利用いただけな|障害|不具合|"
    "エラー|事象|つながりにく|繋がりにく|遅延|復旧|再開|解消|不正アクセス"
)

DEFAULTS: Dict[str, Any] = {
    "state_db": "/var/lib/maintops/state.db",
    "secrets_file": "/etc/maintops/secrets.env",
    "user_agent": "maintops/0.1 (self-hosted notice watcher)",
    "timeout": 20,
    "max_bytes": 2_000_000,
    "alert_after_failures": 2,
    "keep_days": 400,
    # 変更がなくても 1 日 1 回、hour 時 (日本時間) 以降の最初の回に最新のお知らせを送る (ADR 0007)
    "daily_summary": {"enabled": True, "hour": 9},
    "slack": {
        "enabled": True,
        "webhook_env": "SLACK_WEBHOOK_URL",
        "mention": "",
        "mention_on": ["incident"],
        "max_items_per_message": 20,
        "timeout": 20,
    },
    # 既定で無効の取得元のうち、使うものの name (sources を書き直さずに有効にするため)
    "enable_sources": [],
    "sources": [
        {
            "name": "egov",
            "label": "e-Gov電子申請",
            "type": "rss",
            "url": "https://shinsei.e-gov.go.jp/contents/news/egov/egov_info.xml",
            "include": [MAINT_WORDS],
        },
        {
            "name": "egov-maintenance",
            # 一覧ページの定期取得が利用規約で認められるか分からないので、明示したときだけ使う (ADR 0003)
            "enabled": False,
            "label": "e-Gov電子申請 メンテナンス情報",
            "type": "html",
            "url": "https://shinsei.e-gov.go.jp/contents/maintenance",
            "link_pattern": r"^https://shinsei\.e-gov\.go\.jp/contents/maintenance/[^/?#]+\.html$",
        },
        {
            "name": "mynaportal",
            "label": "マイナポータル",
            "type": "html",
            "url": "https://services.digital.go.jp/mynaportal/news",
            "link_pattern": r"^https://services\.digital\.go\.jp/mynaportal/news/[0-9A-Za-z-]+$",
            "include": [MAINT_WORDS],
        },
        {
            "name": "digital",
            "label": "デジタル庁",
            "type": "rss",
            "url": "https://www.digital.go.jp/rss/news.xml",
            "include": ["マイナポータル|マイナンバー|マイナ保険証|e-Gov|公金受取口座", MAINT_WORDS],
        },
    ],
}

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


class ConfigError(Exception):
    pass


def _merge(base: Dict[str, Any], over: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _read(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if path.endswith((".yaml", ".yml")):
        try:
            import yaml  # type: ignore
        except ImportError as e:
            raise ConfigError("YAML の設定には PyYAML が要ります (JSON でも書けます)") from e
        data = yaml.safe_load(text) or {}
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: 一番外は辞書にしてください")
    return data


def load(path: str = "") -> Dict[str, Any]:
    path = path or os.environ.get("MAINTOPS_CONFIG", "")
    if not path:
        for p in ("/etc/maintops/config.json", "/etc/maintops/config.yaml"):
            if os.path.isfile(p):
                path = p
                break
    cfg = _merge(DEFAULTS, _read(path)) if path else copy.deepcopy(DEFAULTS)
    validate(cfg)
    for s in cfg["sources"]:
        if s["name"] in cfg["enable_sources"]:
            s["enabled"] = True
    return cfg


def validate(cfg: Dict[str, Any]) -> None:
    srcs: List[Dict[str, Any]] = cfg.get("sources") or []
    seen = set()
    for s in srcs:
        name = s.get("name", "")
        if not NAME_RE.match(name):
            raise ConfigError(f"source の name が不正です: {name!r}")
        if name in seen:
            raise ConfigError(f"source の name が重複しています: {name}")
        seen.add(name)
        if s.get("type") not in ("rss", "html"):
            raise ConfigError(f"{name}: type は rss か html です")
        if not str(s.get("url", "")).startswith("https://"):
            raise ConfigError(f"{name}: url は https:// で始めてください")
        if s["type"] == "html" and not s.get("link_pattern"):
            raise ConfigError(f"{name}: html には link_pattern が要ります")
        for key in ("include", "exclude"):
            for pat in s.get(key) or []:
                try:
                    re.compile(pat)
                except re.error as e:
                    raise ConfigError(f"{name}: {key} の正規表現が不正です: {pat!r}: {e}") from e
        if s.get("link_pattern"):
            try:
                re.compile(s["link_pattern"])
            except re.error as e:
                raise ConfigError(f"{name}: link_pattern が不正です: {e}") from e
    extra = cfg.get("enable_sources", [])
    if not isinstance(extra, list) or not all(isinstance(n, str) for n in extra):
        raise ConfigError("enable_sources は取得元の name の一覧です")
    unknown = [n for n in extra if n not in seen]
    if unknown:
        raise ConfigError(f"enable_sources に知らない取得元があります: {', '.join(unknown)}")
    daily = cfg.get("daily_summary")
    if not isinstance(daily, dict) or not isinstance(daily.get("enabled"), bool):
        raise ConfigError('daily_summary は {"enabled": true か false, "hour": 0〜23} の形です')
    if type(daily.get("hour")) is not int or not 0 <= daily["hour"] <= 23:
        raise ConfigError("daily_summary の hour は 0〜23 の整数です (日本時間)")
    slack = cfg.get("slack") or {}
    for bad in ("webhook_url", "url"):
        if bad in slack:
            raise ConfigError("Webhook の URL は設定ファイルに書かず、環境変数 (secrets.env) に置いてください")
