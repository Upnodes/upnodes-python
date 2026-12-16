"""Upnodes: authoritative DNS, static sites (Pages), tunnels and code sandboxes from Python.

    from upnodes import Upnodes
    up = Upnodes()                                  # token from UPN_TOKEN
    up.records.set("example.com", "www", "CNAME", ["example.net"])
    up.pages.deploy("./dist", "www.example.com")
    print(up.sandbox.run("print(2 + 2)").stdout)
"""
__version__ = "0.1.1"

from ._http import UpnodesError  # noqa: E402
from .client import SandboxResult, Upnodes  # noqa: E402

__all__ = ["Upnodes", "UpnodesError", "SandboxResult", "__version__"]
