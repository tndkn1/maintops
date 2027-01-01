"""取得。条件付き GET (ETag / Last-Modified) で、変わっていないときは 304 を受けて何もしない。"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional


@dataclass
class Response:
    status: int  # 200 | 304
    body: bytes = b""
    etag: str = ""
    last_modified: str = ""
    charset: str = "utf-8"


class FetchError(Exception):
    pass


class _NoRedirectToOtherScheme(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise FetchError(f"https 以外への転送は追いません: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_NoRedirectToOtherScheme())


def fetch(
    url: str, *, user_agent: str, timeout: int = 20, max_bytes: int = 2_000_000, etag: str = "", last_modified: str = ""
) -> Response:
    if not url.startswith("https://"):
        raise FetchError("https の URL だけ取りに行きます")
    headers = {"User-Agent": user_agent, "Accept": "application/rss+xml, application/xml, text/html;q=0.9, */*;q=0.5"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    req = urllib.request.Request(url, headers=headers)
    try:
        with _opener.open(req, timeout=timeout) as r:
            body = r.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise FetchError(f"応答が大きすぎます (>{max_bytes} バイト)")
            ctype = r.headers.get("Content-Type", "")
            m = re.search(r"charset=([\w-]+)", ctype, re.I)
            return Response(
                status=r.status,
                body=body,
                etag=r.headers.get("ETag", "") or "",
                last_modified=r.headers.get("Last-Modified", "") or "",
                charset=(m.group(1) if m else "utf-8"),
            )
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return Response(status=304, etag=etag, last_modified=last_modified)
        raise FetchError(f"HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise FetchError(f"接続できません: {reason}") from e


def charset_of(resp: Optional[Response]) -> str:
    return (resp.charset if resp else "") or "utf-8"
