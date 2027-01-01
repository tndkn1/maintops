"""状態 DB (SQLite)。見た項目と、通知済みの題名、取得元ごとの取得状況を持つ。"""

from __future__ import annotations

import datetime as dt
import os
import sqlite3
from dataclasses import dataclass
from typing import List, Optional

from .util import iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  source TEXT NOT NULL,
  key TEXT NOT NULL,
  url TEXT NOT NULL,
  title TEXT NOT NULL,
  published TEXT NOT NULL DEFAULT '',
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  notified_title TEXT,          -- 最後に通知した (または基準として登録した) 題名。NULL は未通知
  notified_at TEXT,
  PRIMARY KEY (source, key)
);
CREATE TABLE IF NOT EXISTS sources (
  source TEXT PRIMARY KEY,
  initialized INTEGER NOT NULL DEFAULT 0,  -- 1 回目の取得で基準を作ったか
  etag TEXT NOT NULL DEFAULT '',
  last_modified TEXT NOT NULL DEFAULT '',
  last_ok TEXT,
  last_error TEXT,
  failures INTEGER NOT NULL DEFAULT 0,
  alerted INTEGER NOT NULL DEFAULT 0       -- 取得できない旨を通知済みか
);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,         -- summary_date: 毎日のまとめを最後に送った日 (日本時間)
  value TEXT NOT NULL
);
"""


@dataclass
class Pending:
    source: str
    key: str
    url: str
    title: str
    published: str
    kind: str  # "new" | "update"
    prev_title: str


@dataclass
class Latest:
    url: str
    title: str
    published: str


@dataclass
class SourceState:
    source: str
    initialized: bool
    etag: str
    last_modified: str
    failures: int
    alerted: bool
    last_error: str
    last_ok: str = ""


class Store:
    def __init__(self, path: str) -> None:
        if path != ":memory:":
            d = os.path.dirname(path)
            if d:
                os.makedirs(d, mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # ---- 取得元
    def source(self, name: str) -> SourceState:
        row = self.db.execute(
            "SELECT initialized, etag, last_modified, failures, alerted, last_error, last_ok FROM sources WHERE source=?",
            (name,),
        ).fetchone()
        if not row:
            return SourceState(name, False, "", "", 0, False, "")
        return SourceState(name, bool(row[0]), row[1], row[2], row[3], bool(row[4]), row[5] or "", row[6] or "")

    def _ensure(self, name: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO sources(source) VALUES (?)", (name,))

    def fetch_ok(self, name: str, t: dt.datetime, etag: str, last_modified: str) -> None:
        self._ensure(name)
        self.db.execute(
            "UPDATE sources SET etag=?, last_modified=?, last_ok=?, last_error=NULL, failures=0 WHERE source=?",
            (etag, last_modified, iso(t), name),
        )
        self.db.commit()

    def fetch_failed(self, name: str, error: str) -> int:
        self._ensure(name)
        self.db.execute("UPDATE sources SET failures=failures+1, last_error=? WHERE source=?", (error, name))
        self.db.commit()
        return self.source(name).failures

    def set_alerted(self, name: str, alerted: bool) -> None:
        self._ensure(name)
        self.db.execute("UPDATE sources SET alerted=? WHERE source=?", (int(alerted), name))
        self.db.commit()

    def forget_cache(self, name: str) -> None:
        """ETag を忘れて次回は本文を取り直す (読み取りに失敗したとき用)。"""
        self.db.execute("UPDATE sources SET etag='', last_modified='' WHERE source=?", (name,))
        self.db.commit()

    # ---- 毎日のまとめ
    def summary_date(self) -> str:
        row = self.db.execute("SELECT value FROM meta WHERE key='summary_date'").fetchone()
        return row[0] if row else ""

    def set_summary_date(self, day: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('summary_date', ?)", (day,))
        self.db.commit()

    def latest(self, source: str, limit: int) -> List[Latest]:
        """最後に読めた一覧にあったものを、掲載日の新しい順に返す (一覧から消えたものは除く)。"""
        rows = self.db.execute(
            "SELECT url, title, published FROM items WHERE source=? "
            "AND last_seen = (SELECT MAX(last_seen) FROM items WHERE source=?) "
            "ORDER BY published DESC, first_seen DESC, key DESC LIMIT ?",
            (source, source, limit),
        ).fetchall()
        return [Latest(*r) for r in rows]

    # ---- 項目
    def upsert(
        self, source: str, key: str, url: str, title: str, published: str, t: dt.datetime, baseline: bool
    ) -> None:
        ts = iso(t)
        cur = self.db.execute(
            "UPDATE items SET url=?, title=?, published=?, last_seen=? WHERE source=? AND key=?",
            (url, title, published, ts, source, key),
        )
        if cur.rowcount == 0:
            self.db.execute(
                "INSERT INTO items(source, key, url, title, published, first_seen, last_seen, notified_title, notified_at) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    source,
                    key,
                    url,
                    title,
                    published,
                    ts,
                    ts,
                    title if baseline else None,
                    "baseline" if baseline else None,
                ),
            )

    def mark_initialized(self, source: str) -> None:
        self._ensure(source)
        self.db.execute("UPDATE sources SET initialized=1 WHERE source=?", (source,))

    def commit(self) -> None:
        self.db.commit()

    def pending(self, sources: Optional[List[str]] = None) -> List[Pending]:
        rows = self.db.execute(
            "SELECT source, key, url, title, published, notified_title FROM items "
            "WHERE notified_title IS NULL OR notified_title <> title ORDER BY first_seen, published, source, key"
        ).fetchall()
        out = []
        for s, k, u, ti, pub, nt in rows:
            if sources is not None and s not in sources:
                continue
            out.append(Pending(s, k, u, ti, pub, "new" if nt is None else "update", nt or ""))
        return out

    def mark_notified(self, items: List[Pending], t: dt.datetime) -> None:
        for p in items:
            self.db.execute(
                "UPDATE items SET notified_title=?, notified_at=? WHERE source=? AND key=?",
                (p.title, iso(t), p.source, p.key),
            )
        self.db.commit()

    def prune(self, t: dt.datetime, keep_days: int) -> int:
        """一覧から消えて keep_days 日たった項目を捨てる (未通知のものは残す)。"""
        cutoff = iso(t - dt.timedelta(days=keep_days))
        cur = self.db.execute("DELETE FROM items WHERE last_seen < ? AND notified_title = title", (cutoff,))
        self.db.commit()
        return cur.rowcount
