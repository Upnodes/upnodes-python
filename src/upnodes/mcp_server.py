#!/usr/bin/env python3
"""Upnodes MCP server (needs the extra: pip install "upnodes[mcp]").

Local, for Claude Desktop / Claude Code / Cursor (token from UPN_TOKEN):   upn mcp
Remote (each client sends "Authorization: Bearer upk_…"):                   upn mcp --http --host 0.0.0.0

--- note originali ---
upnodes_mcp.py — server MCP di Upnodes: DNS, Pages, Tunnel e Sandbox come strumenti per gli agenti.

In locale (Claude Code, Claude Desktop, Cursor…), il token arriva dalla variabile UPN_TOKEN:
  UPN_TOKEN=upk_… python3 upnodes_mcp.py

Remoto (mcp.upnodes.net), ogni client manda il suo token in "Authorization: Bearer upk_…":
  python3 upnodes_mcp.py --http --host 100.89.189.114 --port 8110

Il server non ha permessi suoi: ogni chiamata passa all'API con il token dell'utente, quindi un
token in sola lettura dà un agente che può solo leggere. Le azioni che non si annullano chiedono
di ripetere il nome della risorsa (confirm_*), e sono marcate come distruttive per i client.
Richiede: pip install "mcp>=2"
"""
import argparse
import base64
import hashlib
import logging
import os
import sys

from typing import Annotated, Literal

import httpx
from pydantic import Field
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

API = os.environ.get("UPN_API", "https://api.upnodes.net").rstrip("/")
MAX_DEPLOY = 25 * 1024 * 1024          # byte per deploy fatto da un agente
REMOTE = False

def _ann(title: str, kind: str, open_world: bool = False) -> ToolAnnotations:
    """read: solo lettura · write: crea senza distruggere · replace: sovrascrive (idempotente) · delete: irreversibile."""
    return ToolAnnotations(title=title, readOnlyHint=kind == "read",
                           destructiveHint=kind in ("replace", "delete") if kind != "read" else None,
                           idempotentHint=True if kind in ("read", "replace") else None, openWorldHint=open_world)


Domain = Annotated[str, Field(description="Domain already added to the Upnodes account, e.g. 'example.com' "
                                          "(registered domain, no 'www.', no trailing dot). See list_domains.")]
Host = Annotated[str, Field(description="Full hostname on an active domain of the account, e.g. 'www.example.com' "
                                        "or 'example.com'.")]
RecName = Annotated[str, Field(description="Record name relative to the domain: '@' for the domain itself, "
                                           "'www' for www.<domain>, '_dmarc', 'mail', '*' for a wildcard.")]
RecType = Literal["A", "AAAA", "CNAME", "MX", "TXT", "CAA", "SRV", "NS"]
Target = Literal["preview", "production"]

logging.getLogger("httpx").setLevel(logging.WARNING)

mcp = MCPServer(
    name="upnodes",
    log_level="WARNING",
    title="Upnodes",
    website_url="https://upnodes.net",
    instructions=(
        "Upnodes is a European infrastructure service: authoritative DNS, static site hosting (Pages), tunnels that "
        "publish a local service on the user's own domain over HTTPS, and isolated code sandboxes. "
        "Workflow: read the current state first (whoami, list_domains, get_domain, list_sites, list_tunnels) and "
        "tell the user what you are going to change. A domain must be 'active' (nameservers delegated to Upnodes) "
        "before Pages sites or tunnels can use it; only the user can change nameservers at their registrar. "
        "Record names are relative to the domain ('@', 'www'). set_record REPLACES every value of that name and "
        "type: to add a value, send the existing values too. Deletions are irreversible and require repeating the "
        "exact name in confirm_*: always ask the user before deleting. A read-only token only allows read tools. "
        "Docs: https://upnodes.net/en/docs/mcp/"),
)


# ── chiamate all'API ────────────────────────────────────────────────────────
def _token(ctx: Context | None) -> str:
    if REMOTE:
        h = (ctx.headers or {}) if ctx else {}
        auth = h.get("authorization") or h.get("Authorization") or ""
        if not auth.startswith("Bearer ") or len(auth) < 12:
            raise ToolError("missing token: configure the client with the header 'Authorization: Bearer upk_…' "
                            "(Upnodes panel → API tokens)")
        return auth[7:].strip()
    t = os.environ.get("UPN_TOKEN", "")
    if not t:
        raise ToolError("missing token: set the UPN_TOKEN environment variable (Upnodes panel → API tokens)")
    return t


async def call(ctx, method: str, path: str, body=None, raw: bytes | None = None, auth: bool = True):
    headers = {"User-Agent": "upnodes-mcp/1"}  # noqa
    if auth:
        headers["Authorization"] = "Bearer " + _token(ctx)
    async with httpx.AsyncClient(base_url=API, timeout=120) as c:
        if raw is not None:
            headers["Content-Type"] = "application/octet-stream"
            r = await c.request(method, path, content=raw, headers=headers)
        else:
            r = await c.request(method, path, json=body, headers=headers)
    if r.status_code >= 400:
        try:
            d = r.json().get("detail", r.text)
        except ValueError:
            d = r.text
        if isinstance(d, dict):
            msg = d.get("error", "errore")
            extra = {k: v for k, v in d.items() if k != "error"}
            raise ToolError(f"{r.status_code}: {msg}" + (f" — {extra}" if extra else ""))
        if isinstance(d, list):                                  # errori di validazione di FastAPI
            d = "; ".join(f"{'.'.join(str(x) for x in e.get('loc', [])[1:])}: {e.get('msg')}" for e in d)
        raise ToolError(f"{r.status_code}: {d}")
    ct = r.headers.get("content-type", "")
    return r.json() if "json" in ct else r.text


# ── account ────────────────────────────────────────────────────────────────
@mcp.tool(annotations=_ann("Who am I", "read"))
async def whoami(ctx: Context) -> dict:
    """Return the Upnodes account behind the token: email, organisation, the two nameservers assigned to every
    domain of the account, and the token scope ('read' or 'write'). Call it first to know what you are allowed
    to do and which nameservers to give the user."""
    return await call(ctx, "GET", "/v1/auth/me")


# ── DNS ────────────────────────────────────────────────────────────────────
@mcp.tool(annotations=_ann("List domains", "read"))
async def list_domains(ctx: Context) -> list:
    """List the domains of the account. Each item has name, status ('pending' = nameservers not yet delegated to
    Upnodes, 'active' = Upnodes answers for it, 'moved' = nameservers changed away), assigned nameservers and dates."""
    return await call(ctx, "GET", "/v1/zones")


@mcp.tool(annotations=_ann("Get domain", "read"))
async def get_domain(domain: Domain, ctx: Context) -> dict:
    """Return one domain with status and all its DNS record sets (name, type, ttl, contents). Record sets with
    readonly=true are managed by Pages or a tunnel and cannot be changed with set_record or delete_record."""
    return await call(ctx, "GET", f"/v1/zones/{domain}")


@mcp.tool(annotations=_ann("Add domain", "write"))
async def add_domain(
    domain: Annotated[str, Field(description="Registered domain to add, e.g. 'example.com' (not a subdomain).")],
    ctx: Context,
    import_records: Annotated[bool, Field(description="Copy the records the domain publishes today (A, AAAA, MX, "
                                                      "TXT, common subdomains) so website and email keep working "
                                                      "after the nameserver change.")] = True,
) -> dict:
    """Add a domain to the account. The response lists the imported records and the two nameservers the user must
    set at their registrar: give them to the user, only they can change them. The domain stays 'pending' until
    the registry shows the delegation (use check_delegation). If records come from a proxy such as Cloudflare
    (orange cloud), review them with the user before switching."""
    return await call(ctx, "POST", "/v1/zones", {"name": domain, "import_records": import_records})


@mcp.tool(annotations=_ann("Check delegation", "read"))
async def check_delegation(domain: Domain, ctx: Context) -> dict:
    """Ask the registry right now whether the domain is delegated to the Upnodes nameservers. If it is, the domain
    becomes 'active'. Registries can take minutes to hours after the user changes nameservers."""
    return await call(ctx, "POST", f"/v1/zones/{domain}/check")


@mcp.tool(annotations=_ann("Set DNS record", "replace"))
async def set_record(
    domain: Domain,
    name: RecName,
    type: Annotated[RecType, Field(description="Record type. NS is allowed only on subdomains (delegation).")],
    contents: Annotated[list[str], Field(min_length=1, max_length=50, description=(
        "All values of the record set. Formats: A '203.0.113.10'; AAAA '2001:db8::1'; CNAME 'target.example.net'; "
        "MX '10 mail.example.com'; TXT 'v=spf1 include:_spf.example.net ~all' (no quotes needed); "
        "CAA '0 issue \"letsencrypt.org\"'; SRV 'priority weight port target', e.g. '0 5 5060 sip.example.com'."))],
    ctx: Context,
    ttl: Annotated[int, Field(ge=60, le=86400, description="Time to live in seconds.")] = 300,
) -> dict:
    """Create or REPLACE the record set with this name and type: every existing value is overwritten by contents.
    To add one value to an existing set, read it with get_domain and send old and new values together.
    A CNAME cannot coexist with other types on the same name. Changes reach the three nameservers within seconds."""
    return await call(ctx, "PUT", f"/v1/zones/{domain}/records",
                      {"name": name, "type": type.upper(), "ttl": ttl, "contents": contents})


@mcp.tool(annotations=_ann("Delete DNS record", "delete"))
async def delete_record(domain: Domain, name: RecName, type: Annotated[RecType, Field(description="Record type.")],
                        ctx: Context) -> dict:
    """Delete the whole record set with this name and type (all its values). Irreversible: confirm with the user
    first. Record sets managed by Pages or a tunnel cannot be deleted here: delete the site or tunnel instead."""
    return await call(ctx, "DELETE", f"/v1/zones/{domain}/records?" +
                      str(httpx.QueryParams({"record": name, "type": type.upper()})))


@mcp.tool(annotations=_ann("Enable DNSSEC", "write"))
async def enable_dnssec(domain: Domain, ctx: Context) -> dict:
    """Sign the zone with DNSSEC (ECDSA P-256) and return the DS records. Signing is useless until the user adds one
    DS record at their registrar: explain this. If they ever leave Upnodes, they must remove the DS record
    before changing nameservers, or the domain stops resolving."""
    return await call(ctx, "POST", f"/v1/zones/{domain}/dnssec")


@mcp.tool(annotations=_ann("Export zone", "read"))
async def export_zone(domain: Domain, ctx: Context) -> str:
    """Return the complete zone as a BIND zone file (plain text). Useful as a backup before big changes or to move
    the domain to another provider."""
    return await call(ctx, "GET", f"/v1/zones/{domain}/export")


@mcp.tool(annotations=_ann("Delete domain", "delete"))
async def delete_domain(
    domain: Domain,
    confirm_domain: Annotated[str, Field(description="The same domain typed again, as confirmed by the user.")],
    ctx: Context,
) -> dict:
    """Remove the domain from Upnodes with ALL its records, Pages sites and tunnels. Irreversible. Ask the user to
    confirm the exact name and pass it in confirm_domain. If the domain is still delegated to Upnodes, it stops
    resolving until the user changes nameservers."""
    if confirm_domain.strip().lower().rstrip(".") != domain.strip().lower().rstrip("."):
        raise ToolError("confirm_domain does not match domain: ask the user to confirm the exact name")
    return await call(ctx, "DELETE", f"/v1/zones/{domain}")


@mcp.tool(annotations=_ann("DNS lookup", "read", open_world=True))
async def dns_lookup(
    name: Annotated[str, Field(description="Fully qualified name to resolve, e.g. 'www.example.com'. Any domain, "
                                           "not only Upnodes ones.")],
    ctx: Context,
    type: Annotated[Literal["A", "AAAA", "CNAME", "MX", "NS", "TXT", "CAA", "SOA", "SRV"],
                    Field(description="Record type to query.")] = "A",
) -> dict:
    """Query the name on 18 public resolvers worldwide and on its authoritative nameservers, to check whether a
    change has propagated or to inspect any domain. Does not need a token and changes nothing."""
    return await call(ctx, "GET", "/v1/tools/dns?" + str(httpx.QueryParams({"name": name, "type": type.upper()})),
                      auth=False)


# ── Pages ──────────────────────────────────────────────────────────────────
@mcp.tool(annotations=_ann("List sites", "read"))
async def list_sites(ctx: Context) -> list:
    """List the Pages static sites of the account with their production URL, preview URL (anteprima.<host>) and
    the deploys currently live in production and preview."""
    return await call(ctx, "GET", "/v1/pages")


@mcp.tool(annotations=_ann("Get site", "read"))
async def get_site(host: Host, ctx: Context) -> dict:
    """Return one Pages site with its recent deploys (id, status, file count, review state). Deploy ids are used
    by promote_deploy to publish a preview or roll back."""
    return await call(ctx, "GET", f"/v1/pages/{host}")


@mcp.tool(annotations=_ann("Create site", "write"))
async def create_site(
    host: Host,
    ctx: Context,
    replace: Annotated[bool, Field(description="Overwrite A/AAAA/CNAME records already on host. Use only after the "
                                               "user agreed, when a first call returned the conflicts.")] = False,
) -> dict:
    """Create a Pages site on host. The domain must be active in the account. Upnodes creates and locks the A record
    and issues HTTPS automatically. If host already has records, the call fails with the list of conflicts: show
    them to the user and repeat with replace=true only if they agree. Then publish files with deploy_site."""
    return await call(ctx, "POST", "/v1/pages", {"host": host, "replace": replace})


async def _deploy(ctx, host: str, blobs: dict[str, bytes], target: str) -> dict:
    total = sum(len(b) for b in blobs.values())
    if not blobs:
        raise ToolError("no files to publish")
    if total > MAX_DEPLOY:
        raise ToolError(f"too big for an agent deploy ({total / 1e6:.1f} MB, max {MAX_DEPLOY // 2**20} MB): "
                        "use the upn CLI")
    if target not in ("production", "preview"):
        raise ToolError("target must be 'production' or 'preview'")
    files = {p: {"hash": hashlib.sha256(b).hexdigest(), "size": len(b)} for p, b in blobs.items()}
    d = await call(ctx, "POST", f"/v1/pages/{host}/deploys", {"files": files})
    by_hash = {files[p]["hash"]: b for p, b in blobs.items()}
    for h in d["missing"]:
        await call(ctx, "PUT", f"/v1/pages/{host}/deploys/{d['id']}/files/{h}", raw=by_hash[h])
    r = await call(ctx, "POST", f"/v1/pages/{host}/deploys/{d['id']}/finish", {"target": target})
    r["files"], r["uploaded"] = len(blobs), len(d["missing"])
    return r


@mcp.tool(annotations=_ann("Deploy site", "write"))
async def deploy_site(
    host: Host,
    files: Annotated[dict[str, str], Field(description="Text files: {path: content}, e.g. {'index.html': "
                                                         "'<!doctype html>…', 'css/style.css': 'body{…}'}. Paths are "
                                                         "relative to the site root; index.html is served at '/'.")],
    ctx: Context,
    target: Annotated[Target, Field(description="'preview' publishes on anteprima.<host> for review; 'production' "
                                                "publishes on host.")] = "preview",
    binary_files: Annotated[dict[str, str] | None, Field(description="Binary files (images, fonts, PDFs): "
                                                                     "{path: base64 content}.")] = None,
) -> dict:
    """Publish a static site on an existing Pages site. Every deploy replaces the WHOLE site: include all files,
    not only the changed ones. Maximum 25 MB per deploy from an agent. Recommended flow: deploy to 'preview',
    let the user check anteprima.<host>, then promote_deploy the returned id to production. If the response has
    review=true, the anti-phishing check held the deploy for manual review."""
    blobs = {p: c.encode("utf-8") for p, c in files.items()}
    for p, c in (binary_files or {}).items():
        try:
            blobs[p] = base64.b64decode(c, validate=True)
        except ValueError:
            raise ToolError(f"{p}: invalid base64")
    return await _deploy(ctx, host, blobs, target)


@mcp.tool(annotations=_ann("Promote deploy", "replace"))
async def promote_deploy(
    host: Host,
    deploy_id: Annotated[str, Field(description="Id of a finished deploy, from deploy_site or get_site.")],
    ctx: Context,
    target: Annotated[Target, Field(description="Where to put the deploy.")] = "production",
) -> dict:
    """Make an existing deploy live in production (or preview) without uploading anything. Use it to publish a
    preview the user approved, or to roll back to an older deploy. Takes effect within seconds."""
    return await call(ctx, "POST", f"/v1/pages/{host}/deploys/{deploy_id}/promote", {"target": target})


@mcp.tool(annotations=_ann("Delete site", "delete"))
async def delete_site(
    host: Host,
    confirm_host: Annotated[str, Field(description="The same host typed again, as confirmed by the user.")],
    ctx: Context,
) -> dict:
    """Delete the Pages site with all its deploys and its DNS records. Irreversible: ask the user to confirm the
    exact host and pass it in confirm_host. The domain itself stays in the account."""
    if confirm_host.strip().lower().rstrip(".") != host.strip().lower().rstrip("."):
        raise ToolError("confirm_host does not match host: ask the user to confirm the exact name")
    return await call(ctx, "DELETE", f"/v1/pages/{host}")


async def deploy_directory(
    host: Host,
    path: Annotated[str, Field(description="Local folder to publish, e.g. './dist' after a build. '~' is expanded.")],
    ctx: Context,
    target: Annotated[Target, Field(description="'preview' (anteprima.<host>) or 'production'.")] = "preview",
) -> dict:
    """Publish a local folder as the whole site (only available when the server runs locally). Hidden files and
    folders and node_modules are skipped, .well-known is kept. Maximum 25 MB; for bigger sites use the upn CLI."""
    root = os.path.abspath(os.path.expanduser(path))
    if not os.path.isdir(root):
        raise ToolError(f"{root} is not a folder")
    blobs, total = {}, 0
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if (not d.startswith(".") or d == ".well-known") and d != "node_modules"]
        for fn in fns:
            if fn.startswith("."):
                continue
            fp = os.path.join(dp, fn)
            total += os.path.getsize(fp)
            if total > MAX_DEPLOY:
                raise ToolError(f"the folder is bigger than {MAX_DEPLOY // 2**20} MB: use the upn CLI")
            with open(fp, "rb") as f:
                blobs[os.path.relpath(fp, root).replace(os.sep, "/")] = f.read()
    return await _deploy(ctx, host, blobs, target)


# ── Tunnel ─────────────────────────────────────────────────────────────────
TUNNEL_RUN = ("To connect it, the user runs on the machine with the service: "
              "curl -O https://upnodes.net/downloads/upn.py && UPN_TOKEN=<write token> python3 upn.py tunnel run "
              "{host} localhost:<port>")


@mcp.tool(annotations=_ann("List tunnels", "read"))
async def list_tunnels(ctx: Context) -> list:
    """List the tunnels of the account: host, public URL, edge node and whether it is suspended. A tunnel publishes
    a service running on the user's own machine (home server, laptop) at https://<host>."""
    return await call(ctx, "GET", "/v1/tunnels")


@mcp.tool(annotations=_ann("Create tunnel", "write"))
async def create_tunnel(
    host: Host,
    ctx: Context,
    replace: Annotated[bool, Field(description="Overwrite A/AAAA/CNAME records already on host. Use only after the "
                                               "user agreed, when a first call returned the conflicts.")] = False,
) -> dict:
    """Create a tunnel on host (domain must be active; a host cannot be both a Pages site and a tunnel). Upnodes
    points host to its edge and serves HTTPS automatically; traffic reaches the user's machine through an encrypted
    outbound connection, so no ports need to be opened on their router. The user must then start the client on
    their machine: the response includes the exact command. If host already has records, the call fails with the
    conflicts: ask the user and repeat with replace=true."""
    t = await call(ctx, "POST", "/v1/tunnels", {"host": host, "replace": replace})
    t["next_step"] = TUNNEL_RUN.format(host=t.get("host", host))
    return t


@mcp.tool(annotations=_ann("Rotate tunnel token", "delete"))
async def rotate_tunnel_token(host: Host, ctx: Context) -> dict:
    """Issue a new secret for the tunnel, for example if a config file leaked. The running client is disconnected
    and must be started again with upn tunnel run (it downloads the new secret by itself)."""
    r = await call(ctx, "POST", f"/v1/tunnels/{host}/rotate")
    r["next_step"] = TUNNEL_RUN.format(host=host)
    return r


@mcp.tool(annotations=_ann("Delete tunnel", "delete"))
async def delete_tunnel(
    host: Host,
    confirm_host: Annotated[str, Field(description="The same host typed again, as confirmed by the user.")],
    ctx: Context,
) -> dict:
    """Delete the tunnel and its DNS record: https://<host> stops working immediately and the client on the user's
    machine is disconnected. Irreversible: ask the user to confirm the exact host and pass it in confirm_host."""
    if confirm_host.strip().lower().rstrip(".") != host.strip().lower().rstrip("."):
        raise ToolError("confirm_host does not match host: ask the user to confirm the exact name")
    return await call(ctx, "DELETE", f"/v1/tunnels/{host}")


# ── Sandbox ────────────────────────────────────────────────────────────────
@mcp.tool(annotations=_ann("Run code", "write"))
async def run_code(
    code: Annotated[str, Field(min_length=1, max_length=262144, description="Source code to run. Print what you "
                                                                            "need to see: only stdout and stderr "
                                                                            "come back.")],
    ctx: Context,
    lang: Annotated[Literal["python", "bash"], Field(description="'python' (Python 3.12, standard library only) "
                                                                 "or 'bash'.")] = "python",
    stdin: Annotated[str, Field(max_length=65536, description="Text passed on standard input.")] = "",
    timeout: Annotated[int, Field(ge=1, le=30, description="Seconds before the run is killed.")] = 10,
) -> dict:
    """Run Python or Bash in a fresh isolated microVM (1 vCPU, 256 MB RAM, writable /tmp, NO network) that is
    destroyed afterwards: nothing persists between calls, so send all the code needed each time. Good for
    calculations, data transformations and testing snippets. Returns stdout, stderr, exit (0 = success), ms,
    timed_out and truncated (output over the limit). Requires a verified email on the account."""
    return await call(ctx, "POST", "/v1/sandbox/run", {"lang": lang, "code": code, "stdin": stdin, "timeout": timeout})


def main(argv=None):
    global REMOTE
    ap = argparse.ArgumentParser(prog="upn mcp", description="Upnodes MCP server")
    ap.add_argument("--http", action="store_true", help="streamable HTTP invece di stdio (server remoto)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8110)
    ap.add_argument("--public-host", default="mcp.upnodes.net", help="nome con cui arrivano le richieste via Caddy")
    a = ap.parse_args(argv)
    if a.http:
        from mcp.server.transport_security import TransportSecuritySettings
        REMOTE = True
        # La protezione dal DNS rebinding serve ai server locali. Qui il server è pubblico, dietro Caddy, e ogni
        # chiamata porta il suo token Bearer: controllare Host e Origin respingeva solo client veri
        # (Host "mcp.upnodes.net:443", client nel browser). Il CORS lo aggiunge Caddy.
        sec = TransportSecuritySettings(enable_dns_rebinding_protection=False)
        mcp.run("streamable-http", host=a.host, port=a.port, stateless_http=True, json_response=True,
                transport_security=sec)
    else:
        mcp.tool(annotations=_ann("Deploy directory", "write"))(deploy_directory)      # solo in locale: legge le cartelle di chi lo usa
        if not os.environ.get("UPN_TOKEN"):
            print("attenzione: UPN_TOKEN non impostato", file=sys.stderr)
        mcp.run("stdio")


if __name__ == "__main__":
    main()
