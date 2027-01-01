"""フィード (RSS 2.0 / RSS 1.0 / Atom) とお知らせ一覧の HTML から項目を取り出す。"""

from __future__ import annotations

import datetime as dt
import email.utils
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import List, Optional, Pattern, Tuple
from urllib.parse import urldefrag, urljoin

from .util import JST, norm


@dataclass
class Item:
    key: str  # 重複を見分ける値 (リンク。無ければ guid)
    title: str
    url: str
    published: str = ""  # YYYY-MM-DD (分かる範囲で。JST の日付)


class ParseError(Exception):
    pass


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_text(el: ET.Element, name: str) -> str:
    for c in el:
        if _local(c.tag) == name:
            return "".join(c.itertext())
    return ""


def _date(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    try:
        t = email.utils.parsedate_to_datetime(s)
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        return t.astimezone(JST).strftime("%Y-%m-%d")
    except (TypeError, ValueError, IndexError):
        pass
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?)?", s)
    if not m:
        return ""
    if not m.group(4):
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    tz = m.group(7) or "+09:00"
    tz = "+00:00" if tz == "Z" else (tz if ":" in tz else tz[:3] + ":" + tz[3:])
    try:
        t = dt.datetime.fromisoformat(
            f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}:{m.group(5)}:{m.group(6) or '00'}{tz}"
        )
    except ValueError:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return t.astimezone(JST).strftime("%Y-%m-%d")


def _clean_url(base: str, href: str) -> str:
    u = urljoin(base, (href or "").strip())
    return urldefrag(u)[0]


def parse_feed(body: bytes, base_url: str) -> List[Item]:
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise ParseError(f"XML を読めません: {e}") from e
    items: List[Item] = []
    kind = _local(root.tag)
    if kind == "feed":  # Atom
        entries = [e for e in root if _local(e.tag) == "entry"]
        for e in entries:
            title = norm(_child_text(e, "title"))
            link = ""
            for c in e:
                if _local(c.tag) == "link" and c.get("rel", "alternate") == "alternate" and c.get("href"):
                    link = c.get("href", "")
                    break
            gid = norm(_child_text(e, "id"))
            url = _clean_url(base_url, link) if link else ""
            pub = _date(_child_text(e, "published") or _child_text(e, "updated"))
            if title and (url or gid):
                items.append(Item(key=url or gid, title=title, url=url, published=pub))
        return items
    if kind not in ("rss", "RDF"):
        raise ParseError(f"フィードの形ではありません (ルート要素: {kind})")
    for el in root.iter():
        if _local(el.tag) != "item":
            continue
        title = norm(_child_text(el, "title"))
        link = norm(_child_text(el, "link")) or (el.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about") or "")
        gid = norm(_child_text(el, "guid"))
        url = _clean_url(base_url, link) if link else ""
        pub = _date(_child_text(el, "pubDate") or _child_text(el, "date"))
        if title and (url or gid):
            items.append(Item(key=url or gid, title=title, url=url, published=pub))
    return items


DATE_RES = [
    re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"),
    re.compile(r"(?<!\d)(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})(?!\d)"),
]


def find_date(text: str) -> Optional[str]:
    for r in DATE_RES:
        m = r.search(text)
        if m:
            y, mo, d = (int(x) for x in m.groups())
            try:
                return dt.date(y, mo, d).isoformat()
            except ValueError:
                continue
    return None


def last_date(text: str) -> Optional[str]:
    """文中で一番後ろに現れる日付 (記事リンクの直前の日付)。"""
    best = None
    for r in DATE_RES:
        for m in r.finditer(text):
            if best is None or m.start() > best.start():
                best = m
    if not best:
        return None
    y, mo, d = (int(x) for x in best.groups())
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def split_link_date(chunks: List[str]) -> Tuple[Optional[str], str]:
    """リンクの中の、日付だけの要素 (<time> など) を掲載日として題名から分ける。"""
    pub = None
    rest = []
    for c in chunks:
        if pub is None and any(r.fullmatch(c.strip()) for r in DATE_RES):
            pub = find_date(c)
            if pub:
                continue
        rest.append(c)
    return pub, norm("".join(rest))


def split_leading_date(title: str) -> Tuple[Optional[str], str]:
    """「2026年12月28日 題名」の形の先頭の日付を掲載日として分ける。"""
    for r in DATE_RES:
        m = r.match(title)
        if m and title[m.end() :].strip() and find_date(m.group()):
            return find_date(m.group()), norm(title[m.end() :])
    return None, title


class _ListParser(HTMLParser):
    """文書順にテキストとリンクを集める。script / style の中身は捨てる。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.events: List[tuple] = []  # ("text", s) | ("a", href, [text, ...])
        self._skip = 0
        self._a_href: Optional[str] = None
        self._a_text: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template"):
            self._skip += 1
        elif tag == "a" and not self._skip:
            if self._a_href is not None:  # 閉じ忘れの <a>
                self._close_a()
            self._a_href = dict(attrs).get("href") or ""
            self._a_text = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "template"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._a_href is not None:
            self._close_a()

    def _close_a(self):
        self.events.append(("a", self._a_href, self._a_text))
        self._a_href = None
        self._a_text = []

    def handle_data(self, data):
        if self._skip:
            return
        if self._a_href is not None:
            self._a_text.append(data)
        else:
            self.events.append(("text", data))

    def close(self):
        super().close()
        if self._a_href is not None:
            self._close_a()


def parse_html_list(body: bytes, base_url: str, link_pattern: Pattern[str], charset: str = "utf-8") -> List[Item]:
    """お知らせ一覧の HTML から、link_pattern に合う記事リンクを拾う。

    掲載日は、リンクの中の日付だけの要素、隣の記事リンクとの間の文字、リンクの文字の先頭の順に探す。
    題名の途中の日付 (停止の期間など) は掲載日と見なさず、題名からも削らない。「2026年12月28日 タイトル」
    や「日付 | 提供元 | タイトル」の表のように日付が前にある形を基本にし、最初の記事の前に
    日付が無く最後の記事の後にある場合だけ「日付が後ろ」の形として読む。同じ URL は最初のものだけ。
    """
    text = body.decode(charset or "utf-8", errors="replace")
    p = _ListParser()
    p.feed(text)
    p.close()
    found = []  # (url, anchor_chunks, text_before)
    between: List[str] = []
    for ev in p.events:
        if ev[0] == "text":
            between.append(ev[1])
            continue
        _, href, chunks = ev
        url = _clean_url(base_url, href)
        if not link_pattern.search(url):
            between.append("".join(chunks))
            continue
        found.append((url, chunks, " ".join(between)[-300:]))
        between = []
    trailing = " ".join(between)[:300]
    after_layout = bool(found) and not last_date(found[0][2]) and bool(find_date(trailing))
    items: List[Item] = []
    seen = set()
    for i, (url, chunks, before) in enumerate(found):
        pub, title = split_link_date(chunks)
        if not pub and after_layout:
            pub = find_date(found[i + 1][2] if i + 1 < len(found) else trailing)
        elif not pub:
            pub = last_date(before)
        if not pub:
            pub, title = split_leading_date(title)
        if not title or url in seen:
            continue
        seen.add(url)
        items.append(Item(key=url, title=title, url=url, published=pub or ""))
    return items
