"""Tests that need no network: python -m pytest  (or  python tests/test_offline.py)."""
import os
import stat
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from upnodes import Upnodes, UpnodesError, __version__  # noqa: E402
from upnodes.cli import build_parser  # noqa: E402
from upnodes.client import _scan  # noqa: E402
from upnodes.tunnel import local_addr, write_config  # noqa: E402


def test_version():
    assert __version__.count(".") == 2


def test_local_addr():
    assert local_addr("3000") == "127.0.0.1:3000"
    assert local_addr("localhost:8080") == "127.0.0.1:8080"
    assert local_addr("192.168.1.10:8096") == "192.168.1.10:8096"
    try:
        local_addr("nope")
        raise AssertionError("should fail")
    except UpnodesError:
        pass


def test_scan_skips_hidden_and_node_modules():
    d = tempfile.mkdtemp()
    for p in ("index.html", "css/a.css", ".env", ".git/HEAD", "node_modules/x.js", ".well-known/security.txt"):
        os.makedirs(os.path.dirname(os.path.join(d, p)) or d, exist_ok=True)
        open(os.path.join(d, p), "w").write(p)
    assert sorted(_scan(d)) == [".well-known/security.txt", "css/a.css", "index.html"]


def test_tunnel_config_is_private():
    os.environ["UPN_HOME"] = tempfile.mkdtemp()
    p = write_config({"host": "app.example.com", "server": "1.2.3.4:2334", "remote_public_key": "k=",
                      "service": "t1", "token": "secret"}, "3000")
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert 'local_addr = "127.0.0.1:3000"' in open(p).read()


def test_missing_token():
    try:
        Upnodes(token="", api="http://127.0.0.1:9").me()
        raise AssertionError("should fail")
    except UpnodesError as e:
        assert "token" in e.message


def test_cli_parser():
    a = build_parser().parse_args(["pages", "deploy", "./dist", "www.example.com", "--preview"])
    assert a.preview and a.host == "www.example.com"
    a = build_parser().parse_args(["records", "set", "example.com", "@", "TXT", "v=spf1 ~all", "--ttl", "600"])
    assert a.values == ["v=spf1 ~all"] and a.ttl == 600


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("✓", k)
