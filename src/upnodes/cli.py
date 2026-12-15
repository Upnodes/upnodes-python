"""upn — the Upnodes command line.

  export UPN_TOKEN=upk_…
  upn pages deploy ./dist www.example.com [--preview]
  upn tunnel run app.example.com localhost:3000
  upn records set example.com www CNAME example.net
  upn run script.py
  upn mcp
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from . import __version__
from ._http import UpnodesError
from .client import Upnodes


def human(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} GB"


def confirm(a, name: str, what: str):
    if a.yes:
        return
    if not sys.stdin.isatty():
        raise UpnodesError(0, f"refusing to delete {what} without --yes")
    if input(f"Delete {what}? This cannot be undone. Type {name} to confirm: ").strip().rstrip(".").lower() != name.lower().rstrip("."):
        raise UpnodesError(0, "cancelled")


def out(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


# ── account / DNS ───────────────────────────────────────────────────────────
def cmd_whoami(up, a):
    me = up.me()
    u, o, t = me.get("user", {}), me.get("org", {}), me.get("token", {})
    print(f"{u.get('email', '?')}  ·  {t.get('kind', '?')} token, scope {t.get('scope', '?')}")
    ns = [x.rstrip(".") for x in o.get("nameservers") or [] if x]
    if ns:
        print("nameservers for your domains: " + ", ".join(ns))


def cmd_domains_list(up, a):
    rows = up.zones.list()
    if not rows:
        print("no domains yet: upn domains add example.com")
    for z in rows:
        print(f"{z.get('name', '').rstrip('.'):<36} {z.get('status', '')}")


def cmd_domains_add(up, a):
    z = up.zones.add(a.domain, import_records=not a.no_import)
    if a.json:
        return out(z)
    print(f"{a.domain} added. Set these nameservers at your registrar:\n  " + "\n  ".join(z.get("nameservers", [])))
    if z.get("warning"):
        print("note: " + z["warning"])


def cmd_domains_show(up, a):
    z = up.zones.get(a.domain)
    if a.json:
        return out(z)
    print(f"{a.domain}  ·  {z.get('status', '')}")
    for r in z.get("records", []):
        vals = r.get("contents", [])
        print(f"  {r.get('name', ''):<28} {r.get('type', ''):<6} {r.get('ttl', ''):>6}  {' | '.join(vals)}"
              + ("  (managed)" if r.get("readonly") else ""))


def cmd_domains_check(up, a):
    out(up.zones.check(a.domain))


def cmd_domains_export(up, a):
    print(up.zones.export(a.domain), end="")


def cmd_domains_dnssec(up, a):
    out(up.zones.enable_dnssec(a.domain))


def cmd_domains_delete(up, a):
    confirm(a, a.domain, f"the domain {a.domain} with all its records, sites and tunnels")
    up.zones.delete(a.domain)
    print(f"{a.domain} deleted")


def cmd_records_set(up, a):
    up.records.set(a.domain, a.name, a.type, a.values, ttl=a.ttl)
    print(f"{a.name} {a.type.upper()} → {' | '.join(a.values)}")


def cmd_records_delete(up, a):
    up.records.delete(a.domain, a.name, a.type)
    print(f"{a.name} {a.type.upper()} deleted")


def cmd_dns(up, a):
    out(up.dns.lookup(a.name, a.type))


# ── Pages ───────────────────────────────────────────────────────────────────
def cmd_pages_list(up, a):
    rows = up.pages.list()
    if not rows:
        print("no sites yet: upn pages create www.example.com")
    for s in rows:
        p = s.get("production")
        print(f"{s['host']:<40} {'prod ' + p['id'] if p else 'no deploy':<18} {s.get('preview_url', '')}")


def cmd_pages_create(up, a):
    s = up.pages.create(a.host, replace=a.replace)
    print(f"site created: https://{s.get('host', a.host)}\npublish it with:  upn pages deploy ./dist {a.host}")


def cmd_pages_deploy(up, a):
    t0 = time.time()
    tty = sys.stderr.isatty()

    def progress(done, total):
        if tty:
            print(f"\r  uploaded {done}/{total}", end="" if done < total else "\n", file=sys.stderr, flush=True)

    r = up.pages.deploy(a.dir, a.host, preview=a.preview, progress=progress)
    if r.get("review"):
        raise UpnodesError(0, f"uploaded, but {r.get('message', 'the deploy is held for review')}")
    print(f"{r['files']} files ({r['uploaded']} uploaded) published in {time.time() - t0:.1f} s → {r.get('url', '')}")


def cmd_pages_deploys(up, a):
    for d in up.pages.get(a.host).get("deploys", []):
        tags = ", ".join(t for t, on in (("production", d.get("production")), ("preview", d.get("preview"))) if on)
        print(f"{d['id']}  {str(d.get('created_at', ''))[:19].replace('T', ' ')}  {d.get('status', ''):<9} "
              f"{d.get('files', 0):>6} files {human(d.get('bytes', 0)):>9}  {tags}")


def cmd_pages_rollback(up, a):
    up.pages.promote(a.host, a.id, preview=a.preview)
    print(f"{a.id} is now live in {'preview' if a.preview else 'production'}")


def cmd_pages_delete(up, a):
    confirm(a, a.host, f"the site {a.host} with all its deploys")
    up.pages.delete(a.host)
    print(f"{a.host} deleted")


# ── Tunnel ──────────────────────────────────────────────────────────────────
def cmd_tunnel_create(up, a):
    try:
        t = up.tunnels.create(a.host, replace=a.replace)
    except UpnodesError as e:
        if e.status == 409 and isinstance(e.detail, dict) and e.detail.get("conflicts"):
            raise UpnodesError(409, f"{e.message}\nrun again with --replace to overwrite them") from None
        raise
    print(f"tunnel created: {t['url']}\nconnect it with:  upn tunnel run {t['host']} localhost:<port>")


def cmd_tunnel_run(up, a):
    sys.exit(up.tunnels.run(a.host, a.local))


def cmd_tunnel_list(up, a):
    rows = up.tunnels.list()
    if not rows:
        print("no tunnels yet: upn tunnel create app.example.com")
    for t in rows:
        print(f"{t['host']:<40} {t.get('node', ''):<6} {'suspended' if t.get('suspended') else ''}")


def cmd_tunnel_rotate(up, a):
    up.tunnels.rotate(a.host)
    print("new secret issued: restart  upn tunnel run  where the tunnel is connected")


def cmd_tunnel_delete(up, a):
    confirm(a, a.host, f"the tunnel {a.host}")
    up.tunnels.delete(a.host)
    print(f"tunnel {a.host} deleted")


# ── Sandbox ─────────────────────────────────────────────────────────────────
def cmd_run(up, a):
    code = sys.stdin.read() if a.file == "-" else open(a.file, encoding="utf-8").read()
    lang = a.lang or ("bash" if a.file.endswith(".sh") else "python")
    stdin = open(a.stdin, encoding="utf-8").read() if a.stdin else ""
    r = up.sandbox.run(code, lang=lang, stdin=stdin, timeout=a.timeout)
    if r.stdout:
        sys.stdout.write(r.stdout)
    if r.stderr:
        sys.stderr.write(r.stderr)
    if r.error:
        raise UpnodesError(0, r.error)
    note = (" · timed out" if r.timed_out else "") + (" · output truncated" if r.truncated else "")
    print(f"[exit {r.exit} · {r.ms} ms{note}]", file=sys.stderr)
    sys.exit(r.exit if isinstance(r.exit, int) else 1)


def cmd_mcp(up, a):
    try:
        from .mcp_server import main as mcp_main
    except ImportError:
        raise UpnodesError(0, 'the MCP server needs extra packages:  pip install "upnodes[mcp]"') from None
    mcp_main(a.rest)


# ── parser ──────────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="upn", description="Upnodes: DNS, Pages, Tunnel and Sandbox from the terminal.")
    ap.add_argument("--version", action="version", version=f"upn {__version__}")
    sub = ap.add_subparsers(dest="area", required=True)

    sub.add_parser("whoami", help="account behind the token").set_defaults(fn=cmd_whoami)

    dm = sub.add_parser("domains", help="DNS zones").add_subparsers(dest="cmd", required=True)
    dm.add_parser("list").set_defaults(fn=cmd_domains_list)
    p = dm.add_parser("add"); p.add_argument("domain"); p.add_argument("--no-import", action="store_true")
    p.add_argument("--json", action="store_true"); p.set_defaults(fn=cmd_domains_add)
    p = dm.add_parser("show"); p.add_argument("domain"); p.add_argument("--json", action="store_true"); p.set_defaults(fn=cmd_domains_show)
    for name, fn in (("check", cmd_domains_check), ("export", cmd_domains_export), ("dnssec", cmd_domains_dnssec)):
        p = dm.add_parser(name); p.add_argument("domain"); p.set_defaults(fn=fn)
    p = dm.add_parser("delete"); p.add_argument("domain"); p.add_argument("--yes", action="store_true"); p.set_defaults(fn=cmd_domains_delete)

    rc = sub.add_parser("records", help="DNS records").add_subparsers(dest="cmd", required=True)
    p = rc.add_parser("set", help="create or replace a record set")
    p.add_argument("domain"); p.add_argument("name", help="'@', 'www', …"); p.add_argument("type")
    p.add_argument("values", nargs="+"); p.add_argument("--ttl", type=int, default=300); p.set_defaults(fn=cmd_records_set)
    p = rc.add_parser("delete"); p.add_argument("domain"); p.add_argument("name"); p.add_argument("type")
    p.set_defaults(fn=cmd_records_delete)

    p = sub.add_parser("dns", help="look a name up on 18 public resolvers")
    p.add_argument("name"); p.add_argument("type", nargs="?", default="A"); p.set_defaults(fn=cmd_dns, public=True)

    pg = sub.add_parser("pages", help="static sites").add_subparsers(dest="cmd", required=True)
    pg.add_parser("list").set_defaults(fn=cmd_pages_list)
    p = pg.add_parser("create"); p.add_argument("host"); p.add_argument("--replace", action="store_true"); p.set_defaults(fn=cmd_pages_create)
    p = pg.add_parser("deploy", help="publish a folder")
    p.add_argument("dir"); p.add_argument("host"); p.add_argument("--preview", action="store_true"); p.set_defaults(fn=cmd_pages_deploy)
    p = pg.add_parser("deploys", help="deploy history"); p.add_argument("host"); p.set_defaults(fn=cmd_pages_deploys)
    p = pg.add_parser("rollback", help="put an older deploy live")
    p.add_argument("host"); p.add_argument("id"); p.add_argument("--preview", action="store_true"); p.set_defaults(fn=cmd_pages_rollback)
    p = pg.add_parser("delete"); p.add_argument("host"); p.add_argument("--yes", action="store_true"); p.set_defaults(fn=cmd_pages_delete)

    tn = sub.add_parser("tunnel", help="publish a local service on your domain").add_subparsers(dest="cmd", required=True)
    p = tn.add_parser("create"); p.add_argument("host"); p.add_argument("--replace", action="store_true"); p.set_defaults(fn=cmd_tunnel_create)
    p = tn.add_parser("run", help="connect a local service"); p.add_argument("host")
    p.add_argument("local", help="3000, localhost:3000 or 192.168.1.10:8096"); p.set_defaults(fn=cmd_tunnel_run)
    tn.add_parser("list").set_defaults(fn=cmd_tunnel_list)
    p = tn.add_parser("rotate"); p.add_argument("host"); p.set_defaults(fn=cmd_tunnel_rotate)
    p = tn.add_parser("delete"); p.add_argument("host"); p.add_argument("--yes", action="store_true"); p.set_defaults(fn=cmd_tunnel_delete)

    p = sub.add_parser("run", help="run a script in a sandbox microVM")
    p.add_argument("file", help="script path, or - for stdin"); p.add_argument("--lang", choices=["python", "bash"])
    p.add_argument("--stdin", help="file passed on standard input"); p.add_argument("--timeout", type=int, default=10)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("mcp", help='MCP server for AI agents (pip install "upnodes[mcp]")', add_help=False)
    p.add_argument("rest", nargs=argparse.REMAINDER); p.set_defaults(fn=cmd_mcp, public=True)
    return ap


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["mcp"]:                       # all the rest goes to the MCP server's own options
        try:
            return cmd_mcp(None, argparse.Namespace(rest=argv[1:]))
        except UpnodesError as e:
            sys.exit(f"error {e}")
    a = build_parser().parse_args(argv)
    up = Upnodes()
    if not getattr(a, "public", False) and not up._t.token:
        sys.exit("missing UPN_TOKEN: create a token in the panel (API tokens) and  export UPN_TOKEN=upk_…")
    try:
        a.fn(up, a)
    except UpnodesError as e:
        sys.exit(f"error {e}")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
