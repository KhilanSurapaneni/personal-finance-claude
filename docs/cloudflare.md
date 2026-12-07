# Claude on your phone: Cloudflare Tunnel + Access

How the Claude phone app (or claude.ai) reaches the MCP server on your host.
Claude connects from Anthropic's cloud, not from your phone, so `/mcp` must be
reachable over HTTPS from the internet. Cloudflare Tunnel makes that possible
without opening a port, and Cloudflare Access makes sure only you get in.
Both are on Cloudflare's free plans; you need a domain whose DNS is on
Cloudflare.

Only `/mcp` goes through the tunnel. The dashboard never does
([docs/tailscale.md](tailscale.md)). Claude Desktop on the same machine
doesn't need any of this: it starts its own local (stdio) server.

```
Claude (Anthropic cloud) ──HTTPS──▶ Cloudflare Access ──tunnel──▶ cloudflared ──▶ 127.0.0.1:8765/mcp
                                    (signs the owner in,          (outbound only;      (verifies Access's
                                     managed OAuth)                no open ports)       signed JWT again)
```

Two locks, either of which alone keeps strangers out:

1. **Cloudflare Access** only lets the owner's email through (one-time code
   sign-in). Claude's connector signs in with OAuth that Access runs itself.
2. **The server** checks Access's signed token (`Cf-Access-Jwt-Assertion`) on
   every request: signature, issuer, audience, expiry, email. See
   `mcp_server/auth.py`.

## One-time setup

1. **Domain.** Register one in Cloudflare (Domain Registration), or move an
   existing domain's DNS to Cloudflare. Use a neutral subdomain such as
   `mcp.<domain>`.
2. **Zero Trust.** Open Zero Trust, pick a team name
   (`<team>.cloudflareaccess.com`), choose the Free plan. Check that
   *One-time PIN* is a login method.
3. **Tunnel.**
   ```bash
   brew install cloudflared
   cloudflared tunnel login                 # pick the domain in the browser
   cloudflared tunnel create finance        # writes ~/.cloudflared/<id>.json (secret)
   cloudflared tunnel route dns finance mcp.<domain>
   ```
   Copy `deploy/cloudflared/config.example.yml` to `~/.cloudflared/config.yml`,
   fill it in, and check it with `cloudflared tunnel ingress validate`.
4. **Access application.** Zero Trust → Access → Applications → Add →
   *Self-hosted*:
   - Domain: `mcp.<domain>` (whole hostname).
   - Policy: **Allow**, Include → Emails → the owner's email only.
   - Advanced settings → **Managed OAuth**: on. Under **Allowed redirect URIs**
     add Claude's callbacks:
     ```
     https://claude.ai/api/mcp/auth_callback
     https://claude.com/api/mcp/auth_callback
     ```
     Leave *Allow localhost clients* and *Allow loopback clients* off.
     Without the callbacks, Claude fails with "Couldn't register with … sign-in
     service".
   - Copy the **Application Audience (AUD) Tag**.
5. **`.env`** (see `.env.example`): `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD`,
   `MCP_ALLOWED_EMAILS`, `MCP_PUBLIC_HOST`. `uv run python -m sync.cli setup`
   asks for these and saves them.
6. **Run** as background jobs (macOS):
   ```bash
   uv run python -m sync.cli launchd install mcp tunnel
   uv run python -m sync.cli launchd status
   ```
   Or by hand in two terminals while trying it out:
   `uv run python -m mcp_server --http --port 8765` and
   `cloudflared tunnel run finance`.

   **Docker:** skip `brew install` and the launchd jobs. Create the tunnel
   the same way, then follow [docs/docker.md](docker.md): the tunnel config
   comes from `deploy/cloudflared/config.docker.example.yml` and the
   `cloudflared` service runs it.
7. **Connect Claude.** claude.ai → Settings → Connectors → *Add custom
   connector*, URL `https://mcp.<domain>/mcp`, no other fields → Connect →
   sign in with the emailed code. The connector then appears in the phone app.

## Checks

- `curl -sI https://mcp.<domain>/mcp` → `401` with `server: cloudflare` and a
  `www-authenticate: Bearer realm="OAuth"` header (Access is in front).
- A private browser window on `https://mcp.<domain>/mcp` → Cloudflare sign-in,
  never the server.
- From Claude: "What's my net worth?" works, and the server log shows
  `POST /mcp … 200`.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Browser: "can't find the server" | DNS record missing: run `cloudflared tunnel route dns …` again; check with `dig +short mcp.<domain>`. |
| Claude: "Couldn't register with … sign-in service" | Claude's callback URLs aren't in Managed OAuth → Allowed redirect URIs. Fix, then remove and re-add the connector. |
| Tool calls fail; server log shows `Rejected /mcp request: …` | The reason names the failing check: wrong `CF_ACCESS_AUD`, team domain, or email in `.env`. |
| Connector errors only sometimes | The host slept, or the server/tunnel isn't running (`sync.cli launchd status`). |

## Turning it off (incident)

- Fastest: stop `cloudflared` (or delete the Access application's policy) —
  nothing reaches the host.
- Cut Claude's access: Zero Trust → Access → revoke the owner's sessions, and
  remove the connector in Claude.
- Full procedure (Plaid revocation, secret rotation):
  [docs/runbook.md, Incident procedure](runbook.md#incident-procedure).
