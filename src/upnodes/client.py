"""The Upnodes client. Every method maps to one API call and returns the API's JSON (dicts and lists)."""
from __future__ import annotations

import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Union

from ._http import Transport, UpnodesError, quote

DEFAULT_API = "https://api.upnodes.net"
Files = Union[str, "os.PathLike[str]", Mapping[str, Union[str, bytes]]]


class Upnodes:
    """Client for the Upnodes API.

    token: API token from the panel (defaults to $UPN_TOKEN). A read-only token can only read.
    api:   API base URL (defaults to $UPN_API or https://api.upnodes.net).
    """

    def __init__(self, token: str | None = None, api: str | None = None, timeout: float = 60):
        self._t = Transport(api or os.environ.get("UPN_API") or DEFAULT_API,
                            token if token is not None else os.environ.get("UPN_TOKEN", ""), timeout)
        self.zones = Zones(self._t)
        self.records = Records(self._t)
        self.pages = Pages(self._t)
        self.tunnels = Tunnels(self._t)
        self.sandbox = Sandbox(self._t)
        self.dns = Dns(self._t)

    def me(self) -> dict:
        """Account behind the token: email, nameservers assigned to your domains, token scope."""
        return self._t.request("GET", "/v1/auth/me")

    def __repr__(self) -> str:
        return f"Upnodes(api={self._t.api!r})"


class _Area:
    def __init__(self, t: Transport):
        self._t = t


class Zones(_Area):
    """Domains (DNS zones) of the account."""

    def list(self) -> list:
        return self._t.request("GET", "/v1/zones")

    def get(self, domain: str) -> dict:
        """The domain with its status and all record sets."""
        return self._t.request("GET", f"/v1/zones/{quote(domain)}")

    def add(self, domain: str, import_records: bool = True) -> dict:
        """Add a domain. The response holds the two nameservers to set at your registrar."""
        return self._t.request("POST", "/v1/zones", {"name": domain, "import_records": import_records})

    def check(self, domain: str) -> dict:
        """Ask the registry now whether the domain is delegated to Upnodes (pending → active)."""
        return self._t.request("POST", f"/v1/zones/{quote(domain)}/check")

    def export(self, domain: str) -> str:
        """The whole zone as a BIND zone file."""
        return self._t.request("GET", f"/v1/zones/{quote(domain)}/export")

    def enable_dnssec(self, domain: str) -> dict:
        """Sign the zone; returns the DS records to add at your registrar."""
        return self._t.request("POST", f"/v1/zones/{quote(domain)}/dnssec")

    def delete(self, domain: str) -> dict:
        """Remove the domain with all its records, sites and tunnels. Irreversible."""
        return self._t.request("DELETE", f"/v1/zones/{quote(domain)}")


class Records(_Area):
    """Record sets. Names are relative to the domain: '@', 'www', '_dmarc'."""

    def set(self, domain: str, name: str, type: str, contents: Iterable[str], ttl: int = 300) -> dict:
        """Create or REPLACE the record set (name, type) with exactly `contents`."""
        return self._t.request("PUT", f"/v1/zones/{quote(domain)}/records",
                               {"name": name, "type": type.upper(), "ttl": ttl, "contents": list(contents)})

    def delete(self, domain: str, name: str, type: str) -> dict:
        return self._t.request("DELETE", f"/v1/zones/{quote(domain)}/records",
                               query={"record": name, "type": type.upper()})


def _scan(root: str) -> dict:
    """{path: (abs_path, sha256, size)} for a folder, skipping hidden files and node_modules (keeps .well-known)."""
    out = {}
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x == ".well-known" or not (x.startswith(".") or x == "node_modules"))
        for n in sorted(names):
            full = os.path.join(d, n)
            if n.startswith(".") or not os.path.isfile(full):
                continue
            h = hashlib.sha256()
            with open(full, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            out[os.path.relpath(full, root).replace(os.sep, "/")] = (full, h.hexdigest(), os.path.getsize(full))
    return out


class Pages(_Area):
    """Static sites served with automatic HTTPS."""

    def list(self) -> list:
        return self._t.request("GET", "/v1/pages")

    def get(self, host: str) -> dict:
        """The site with its recent deploys."""
        return self._t.request("GET", f"/v1/pages/{quote(host)}")

    def create(self, host: str, replace: bool = False) -> dict:
        """Create a site on host (its domain must be active). replace=True overwrites existing A/AAAA/CNAME."""
        return self._t.request("POST", "/v1/pages", {"host": host, "replace": replace})

    def delete(self, host: str) -> dict:
        return self._t.request("DELETE", f"/v1/pages/{quote(host)}")

    def promote(self, host: str, deploy_id: str, preview: bool = False) -> dict:
        """Put an existing deploy live (publish an approved preview, or roll back)."""
        return self._t.request("POST", f"/v1/pages/{quote(host)}/deploys/{deploy_id}/promote",
                               {"target": "preview" if preview else "production"})

    def deploy(self, files: Files, host: str, preview: bool = False,
               progress: Callable[[int, int], None] | None = None, workers: int = 6) -> dict:
        """Publish a whole site: a folder path, or a dict {path: str | bytes}.

        Only files the server does not have yet are uploaded. Returns the API answer with `url`;
        if `review` is true the anti-phishing check held the deploy for manual review.
        """
        if isinstance(files, Mapping):
            blobs = {p: (c.encode() if isinstance(c, str) else bytes(c)) for p, c in files.items()}
            entries = {p: (None, hashlib.sha256(b).hexdigest(), len(b)) for p, b in blobs.items()}
        else:
            root = os.fspath(files)
            if not os.path.isdir(root):
                raise UpnodesError(0, f"folder not found: {root}")
            blobs, entries = {}, _scan(root)
        if not entries:
            raise UpnodesError(0, "nothing to publish")
        sp = f"/v1/pages/{quote(host)}"
        d = self._t.request("POST", sp + "/deploys",
                            {"files": {p: {"hash": h, "size": n} for p, (_, h, n) in entries.items()}})
        by_hash = {h: (p, full) for p, (full, h, _) in entries.items()}

        def send(h: str):
            p, full = by_hash[h]
            if full is None:
                body = blobs[p]
            else:
                with open(full, "rb") as f:
                    body = f.read()
            for attempt in range(3):
                try:
                    return self._t.request("PUT", f"{sp}/deploys/{d['id']}/files/{h}", raw=body, timeout=300)
                except UpnodesError as e:
                    if attempt == 2 or not (e.status == 0 or e.status >= 500):
                        raise
                    time.sleep(1 + attempt)

        todo, done = list(d["missing"]), 0
        with ThreadPoolExecutor(max(1, workers)) as ex:
            for fut in as_completed([ex.submit(send, h) for h in todo]):
                fut.result()
                done += 1
                if progress:
                    progress(done, len(todo))
        r = self._t.request("POST", f"{sp}/deploys/{d['id']}/finish", {"target": "preview" if preview else "production"})
        r.setdefault("id", d["id"])
        r["files"], r["uploaded"] = len(entries), len(todo)
        return r


class Tunnels(_Area):
    """Publish a service on your own machine at https://<host> without opening ports."""

    def list(self) -> list:
        return self._t.request("GET", "/v1/tunnels")

    def get(self, host: str) -> dict:
        return self._t.request("GET", f"/v1/tunnels/{quote(host)}")

    def create(self, host: str, replace: bool = False) -> dict:
        return self._t.request("POST", "/v1/tunnels", {"host": host, "replace": replace})

    def delete(self, host: str) -> dict:
        return self._t.request("DELETE", f"/v1/tunnels/{quote(host)}")

    def rotate(self, host: str) -> dict:
        """New secret: the running client disconnects and must be started again."""
        return self._t.request("POST", f"/v1/tunnels/{quote(host)}/rotate")

    def client_config(self, host: str) -> dict:
        """Connection details for the client, including its secret (write token only)."""
        return self._t.request("GET", f"/v1/tunnels/{quote(host)}/client")

    def run(self, host: str, local: str) -> int:
        """Connect host to a local address ('3000', 'localhost:3000', '192.168.1.10:8096'). Blocks until stopped."""
        from .tunnel import run
        return run(self.client_config(host), local)


@dataclass
class SandboxResult:
    stdout: str = ""
    stderr: str = ""
    exit: int | None = None
    ms: int = 0
    timed_out: bool = False
    truncated: bool = False
    queue_ms: int = 0
    error: str | None = None
    raw: dict = field(default_factory=dict, repr=False)

    @property
    def ok(self) -> bool:
        return self.exit == 0 and not self.timed_out and not self.error


class Sandbox(_Area):
    """Run code in a fresh microVM: 1 vCPU, 256 MB, no network, destroyed afterwards."""

    def run(self, code: str, lang: str = "python", stdin: str = "", timeout: int = 10) -> SandboxResult:
        r = self._t.request("POST", "/v1/sandbox/run",
                            {"lang": lang, "code": code, "stdin": stdin, "timeout": timeout}, timeout=timeout + 60)
        known = {k: r.get(k) for k in SandboxResult.__dataclass_fields__ if k in r and k != "raw"}
        return SandboxResult(**known, raw=r)


class Dns(_Area):
    def lookup(self, name: str, type: str = "A") -> dict:
        """Resolve name on 18 public resolvers and on its authoritative nameservers (no token needed)."""
        return self._t.request("GET", "/v1/tools/dns", query={"name": name, "type": type.upper()}, auth=False)
