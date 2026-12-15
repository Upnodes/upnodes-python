# upnodes

Python client and command line for [Upnodes](https://upnodes.net): authoritative DNS with nameservers in Italy,
France and Germany, static sites with automatic HTTPS (Pages), tunnels that publish a service on your own machine
at `https://<your-domain>` without opening ports, and isolated code sandboxes. Free during beta.

```bash
pip install upnodes
export UPN_TOKEN=upk_…          # Upnodes panel → API tokens
```

No dependencies beyond the Python standard library (3.10+).

## Command line

```bash
upn whoami                                         # account and nameservers
upn domains add example.com                        # then set the two nameservers at your registrar
upn records set example.com www CNAME example.net
upn pages create www.example.com
upn pages deploy ./dist www.example.com --preview  # https://anteprima.www.example.com
upn pages rollback www.example.com <deploy-id>     # put any deploy back in production
upn tunnel create app.example.com
upn tunnel run app.example.com localhost:3000      # https://app.example.com → your machine
upn run script.py                                  # run in a network-less microVM
upn dns example.com MX                             # lookup on 18 public resolvers
```

## Python

```python
from upnodes import Upnodes

up = Upnodes()                                     # token from UPN_TOKEN

up.records.set("example.com", "@", "MX", ["10 mx.example.net"])

r = up.pages.deploy("./dist", "www.example.com", preview=True)
print(r["url"])                                    # check it, then:
up.pages.promote("www.example.com", r["id"])

up.pages.deploy({"index.html": "<h1>Hello</h1>"}, "www.example.com")   # straight from a dict

res = up.sandbox.run("print(sum(range(10)))")
print(res.stdout, res.ok)
```

Errors raise `upnodes.UpnodesError` with `.status` (HTTP code) and `.message`.

## MCP server for AI agents

```bash
pip install "upnodes[mcp]"
upn mcp                                            # stdio server for Claude Desktop, Claude Code, Cursor
```

Or connect your client to the hosted server at `https://mcp.upnodes.net/mcp` with the header
`Authorization: Bearer upk_…`. Docs: <https://upnodes.net/en/docs/mcp/>.

## Notes

- A read-only token gives read-only access: handy for agents and dashboards.
- Every Pages deploy replaces the whole site; only files the server does not have yet are uploaded.
- `upn tunnel run` downloads [rathole](https://github.com/rathole-org/rathole) once into `~/.upnodes/bin`,
  checked against a pinned SHA-256. Set `UPN_RATHOLE` to use your own binary.
- `UPN_API` points the client to another API base URL.

Status: <https://status.upnodes.net> · Issues: GitHub issues or the "Report a problem" button in the panel.
