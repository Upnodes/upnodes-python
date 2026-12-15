"""Tunnel client: downloads rathole once (checked against a pinned sha256) and connects it to Upnodes."""
from __future__ import annotations

import hashlib
import io
import os
import platform
import stat
import subprocess
import sys
import urllib.request
import zipfile

from ._http import UpnodesError

RATHOLE_VER = "v0.5.0"
RATHOLE = {  # platform → (release asset, sha256)
    "linux-x86_64": ("rathole-x86_64-unknown-linux-gnu.zip", "3e7d0d0f365120cd3cd351d147d1a12ee960c8068b464d4dd533a3821873b80e"),
    "linux-aarch64": ("rathole-aarch64-unknown-linux-musl.zip", "fa4a6fc63d86f8f1faa7c103a845e4715ce79a048455c0eec897b27237576564"),
    "linux-armv7l": ("rathole-armv7-unknown-linux-musleabihf.zip", "e8662d80d2cc9acc5f8f4d8a1c1a5ff7717b2fa71919a405d0eed8b64c8c1d88"),
    "linux-armv6l": ("rathole-arm-unknown-linux-musleabihf.zip", "ee5d276260040e43272cdf7c70c51e4a03a959e0bd4f3f4752edb02569c7736a"),
    "darwin": ("rathole-x86_64-apple-darwin.zip", "768789bf3298d6ebcd03995ad1a0af4de83af5d894030c67e70edc229f61bd75"),
    "windows": ("rathole-x86_64-pc-windows-msvc.zip", "2f3b4900a63d32a14e1578b2de68f78daad89b7c47b9388c26d922962faef430"),
}


def home() -> str:
    return os.environ.get("UPN_HOME") or os.path.join(os.path.expanduser("~"), ".upnodes")


def platform_key() -> str:
    sysname, mach = platform.system().lower(), platform.machine().lower()
    key = "windows" if sysname == "windows" else "darwin" if sysname == "darwin" else f"linux-{mach}"
    return {"linux-amd64": "linux-x86_64", "linux-arm64": "linux-aarch64"}.get(key, key)


def rathole_bin(log=lambda m: print(m, file=sys.stderr)) -> str:
    """Path to rathole: $UPN_RATHOLE, or a verified copy in ~/.upnodes/bin downloaded the first time."""
    if os.environ.get("UPN_RATHOLE"):
        return os.environ["UPN_RATHOLE"]
    key = platform_key()
    if key not in RATHOLE:
        raise UpnodesError(0, f"no prebuilt rathole for {key}: install it and set UPN_RATHOLE to its path")
    exe = os.path.join(home(), "bin", "rathole.exe" if key == "windows" else "rathole")
    if os.path.exists(exe):
        return exe
    name, sha = RATHOLE[key]
    log(f"downloading rathole {RATHOLE_VER} ({name})…")
    url = f"https://github.com/rathole-org/rathole/releases/download/{RATHOLE_VER}/{name}"
    with urllib.request.urlopen(url, timeout=120) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != sha:
        raise UpnodesError(0, "rathole sha256 mismatch: the download was cut or tampered with, try again")
    os.makedirs(os.path.dirname(exe), exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        member = next(n for n in z.namelist() if os.path.basename(n) in ("rathole", "rathole.exe"))
        with open(exe + ".tmp", "wb") as f:
            f.write(z.read(member))
    os.chmod(exe + ".tmp", 0o755)
    os.replace(exe + ".tmp", exe)
    return exe


def local_addr(s: str) -> str:
    s = str(s).strip()
    if s.isdigit():
        return f"127.0.0.1:{s}"
    host, _, port = s.rpartition(":")
    if not port.isdigit() or not host:
        raise UpnodesError(0, "invalid local address: use 3000, localhost:3000 or 192.168.1.10:8096")
    return f"{'127.0.0.1' if host == 'localhost' else host}:{port}"


def write_config(cfg: dict, local: str) -> str:
    """Write the rathole client config (mode 600, it holds the tunnel secret) and return its path."""
    dst = local_addr(local)
    path = os.path.join(home(), "tunnels", cfg["host"] + ".toml")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = (f'[client]\nremote_addr = "{cfg["server"]}"\nheartbeat_timeout = 75\nretry_interval = 2\n\n'
            f'[client.transport]\ntype = "noise"\n\n[client.transport.noise]\n'
            f'remote_public_key = "{cfg["remote_public_key"]}"\n\n'
            f'[client.services.{cfg["service"]}]\ntoken = "{cfg["token"]}"\nlocal_addr = "{dst}"\n')
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, stat.S_IRUSR | stat.S_IWUSR)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(path + ".tmp", path)
    return path


def run(cfg: dict, local: str) -> int:
    conf = write_config(cfg, local)
    exe = rathole_bin()
    print(f"https://{cfg['host']}  →  {local_addr(local)}   (Ctrl+C to stop)", flush=True)
    env = {**os.environ, "RUST_LOG": os.environ.get("RUST_LOG", "warn")}
    try:
        return subprocess.run([exe, "--client", conf], env=env).returncode
    except KeyboardInterrupt:
        print("\ntunnel stopped")
        return 0
    except OSError as e:
        hint = " (on Apple silicon install Rosetta: softwareupdate --install-rosetta)" if sys.platform == "darwin" else ""
        raise UpnodesError(0, f"cannot start rathole: {e}{hint}") from None
