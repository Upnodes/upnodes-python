"""Minimal HTTP layer on the standard library: no dependencies, Python 3.10+."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import __version__


class UpnodesError(Exception):
    """An API call failed. `status` is the HTTP code (0 if the API was unreachable)."""

    def __init__(self, status: int, message: str, detail: Any = None):
        super().__init__(f"{status}: {message}" if status else message)
        self.status, self.message, self.detail = status, message, detail


def quote(s: str) -> str:
    return urllib.parse.quote(s.strip().lower().rstrip("."), safe="")


class Transport:
    def __init__(self, api: str, token: str, timeout: float = 60):
        self.api, self.token, self.timeout = api.rstrip("/"), token, timeout

    def request(self, method: str, path: str, body: Any = None, raw: bytes | None = None,
                query: dict | None = None, timeout: float | None = None, auth: bool = True) -> Any:
        url = self.api + path + ("?" + urllib.parse.urlencode(query) if query else "")
        headers = {"User-Agent": f"upnodes-python/{__version__}", "Accept": "application/json"}
        if auth:
            if not self.token:
                raise UpnodesError(0, "missing token: pass token=... or set UPN_TOKEN (panel → API tokens)")
            headers["Authorization"] = "Bearer " + self.token
        data = None
        if raw is not None:
            data, headers["Content-Type"] = raw, "application/octet-stream"
        elif body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                payload = r.read()
                if "json" in (r.headers.get("Content-Type") or ""):
                    return json.loads(payload or b"null")
                return payload.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise _error(e) from None
        except urllib.error.URLError as e:
            raise UpnodesError(0, f"API unreachable ({e.reason})") from None


def _error(e: urllib.error.HTTPError) -> UpnodesError:
    try:
        d = json.loads(e.read()).get("detail")
    except Exception:
        d = e.reason
    msg = d
    if isinstance(d, dict):
        msg = d.get("error", str(d))
    elif isinstance(d, list):                       # FastAPI validation errors
        msg = "; ".join(f"{'.'.join(str(x) for x in i.get('loc', [])[1:])}: {i.get('msg')}" for i in d)
    return UpnodesError(e.code, str(msg), d)
