from __future__ import annotations

import datetime as dt
import logging
import os
import re

log = logging.getLogger("maintops")

JST = dt.timezone(dt.timedelta(hours=9), "JST")


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def fmt_jst(t: dt.datetime) -> str:
    return t.astimezone(JST).strftime("%Y-%m-%d %H:%M JST")


_WS = re.compile(r"\s+")


def norm(s: str) -> str:
    """空白をまとめて前後を落とす (タイトルの比較用)。"""
    return _WS.sub(" ", s or "").strip()


def load_env_file(path: str) -> None:
    """KEY=VALUE 形式のファイルを読み、まだ設定されていない環境変数だけ入れる。"""
    if not path or not os.path.isfile(path):
        return
    try:
        f = open(path, encoding="utf-8")
    except PermissionError:
        # systemd の EnvironmentFile で渡されている場合は、ここで読めなくてよい
        return
    with f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k.startswith("export "):
                k = k[len("export ") :].strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            os.environ.setdefault(k, v)


def setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
