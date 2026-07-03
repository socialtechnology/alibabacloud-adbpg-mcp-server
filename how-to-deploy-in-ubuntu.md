# How to Deploy on Ubuntu with systemd

This guide runs the AnalyticDB PostgreSQL MCP Server in the background with `systemd`, using environment files so you do not need to export variables manually.

Deployment architecture:

- `adbpg-mcp-server`: internal MCP backend, listening on `127.0.0.1:3000`.
- `adbpg-oauth-proxy`: OAuth proxy for Claude.ai, listening on `127.0.0.1:3001`.
- HTTPS reverse proxy, such as Nginx or Caddy, exposing `https://mcp.example.com/mcp` to `127.0.0.1:3001`.

Claude.ai requires a public HTTPS URL. Do not expose the MCP backend directly to the internet.

## 1. Install Dependencies

```bash
sudo apt update
sudo apt install -y git curl python3 python3-venv nginx
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Enable `uv` for the current shell and install it into a stable system path:

```bash
source "$HOME/.local/bin/env"
uv --version
sudo install -m 755 "$HOME/.local/bin/uv" /usr/local/bin/uv
```

## 2. Create a Linux User

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin adbpgmcp
sudo -H -u adbpgmcp /usr/local/bin/uv python install 3.11
```

## 3. Deploy the Source Code

Example application path:

```bash
sudo mkdir -p /opt/adbpg-mcp-server
sudo chown -R "$USER":"$USER" /opt/adbpg-mcp-server
git clone https://github.com/aliyun/alibabacloud-adbpg-mcp-server.git /opt/adbpg-mcp-server
sudo chown -R adbpgmcp:adbpgmcp /opt/adbpg-mcp-server
sudo -H -u adbpgmcp sh -c 'cd /opt/adbpg-mcp-server && /usr/local/bin/uv sync --python 3.11'
```

If you are deploying from a local source tree, copy this repository to `/opt/adbpg-mcp-server`, then run:

```bash
sudo chown -R adbpgmcp:adbpgmcp /opt/adbpg-mcp-server
sudo -H -u adbpgmcp sh -c 'cd /opt/adbpg-mcp-server && /usr/local/bin/uv sync --python 3.11'
```

## 4. Create Environment Files

Create the configuration directory:

```bash
sudo mkdir -p /etc/adbpg-mcp
sudo chmod 750 /etc/adbpg-mcp
```

### Backend MCP Environment

Create `/etc/adbpg-mcp/backend.env`:

```ini
ADBPG_HOST=your-adbpg-host
ADBPG_PORT=5432
ADBPG_USER=your-db-user
ADBPG_PASSWORD=your-db-password
ADBPG_DATABASE=your-db-name

# Internal token used only between the OAuth proxy and MCP backend.
MCP_AUTH_TOKEN=replace-with-long-random-internal-token

# Optional logging verbosity (DEBUG, INFO, WARNING, ERROR). Defaults to INFO.
# Avoid DEBUG in production; it is very verbose and may log request details.
# LOG_LEVEL=INFO

# Optional GraphRAG
# GRAPHRAG_API_KEY=
# GRAPHRAG_BASE_URL=
# GRAPHRAG_LLM_MODEL=
# GRAPHRAG_EMBEDDING_MODEL=
# GRAPHRAG_EMBEDDING_API_KEY=
# GRAPHRAG_EMBEDDING_BASE_URL=

# Optional LLM Memory
# LLMEMORY_API_KEY=
# LLMEMORY_BASE_URL=
# LLMEMORY_LLM_MODEL=
# LLMEMORY_EMBEDDING_MODEL=
# LLMEMORY_ENABLE_GRAPH=false
```

### OAuth Proxy Environment

Create `/etc/adbpg-mcp/oauth-proxy.env`:

```ini
# Public URL entered in Claude.ai.
MCP_PUBLIC_URL=https://mcp.example.com/mcp

# Internal backend URL.
MCP_BACKEND_URL=http://127.0.0.1:3000/mcp

# Must match backend.env.
MCP_AUTH_TOKEN=replace-with-long-random-internal-token

# OAuth provider configuration.
OAUTH_AUTHORIZATION_SERVER_ISSUER=https://issuer.example.com
OAUTH_INTROSPECTION_URL=https://issuer.example.com/oauth2/introspect

# Client credential used by the proxy to introspect access tokens.
OAUTH_INTROSPECTION_CLIENT_ID=proxy-introspection-client-id
OAUTH_INTROSPECTION_CLIENT_SECRET=proxy-introspection-client-secret

OAUTH_TOKEN_CACHE_SECONDS=30
MCP_RESOURCE_NAME="AnalyticDB PostgreSQL MCP Server"

# Optional hardening. Leave these commented out until the connection works.
# Only enable them after confirming your OAuth provider returns matching
# "scope" and "aud" claims in the introspection response; otherwise every
# valid request is rejected with 401/403.
# OAUTH_REQUIRED_SCOPES=adbpg:mcp
# OAUTH_EXPECTED_AUDIENCE=https://mcp.example.com/mcp

# Optional logging verbosity (DEBUG, INFO, WARNING, ERROR). Defaults to INFO.
# LOG_LEVEL=INFO
```

> **Note:** With `OAUTH_REQUIRED_SCOPES` and `OAUTH_EXPECTED_AUDIENCE` left commented out, the proxy accepts any active token from your provider. Get the connection working this way first, then enable them for tighter access control once you have confirmed your provider returns matching `scope`/`aud` claims.

Lock down the environment files:

```bash
sudo chown -R root:adbpgmcp /etc/adbpg-mcp
sudo chmod 640 /etc/adbpg-mcp/*.env
```

## 5. Create systemd Services

### MCP Backend Service

Create `/etc/systemd/system/adbpg-mcp-backend.service`:

```ini
[Unit]
Description=AnalyticDB PostgreSQL MCP Backend
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=adbpgmcp
Group=adbpgmcp
WorkingDirectory=/opt/adbpg-mcp-server
EnvironmentFile=/etc/adbpg-mcp/backend.env
ExecStart=/opt/adbpg-mcp-server/.venv/bin/adbpg-mcp-server --transport http --host 127.0.0.1 --port 3000
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

### OAuth Proxy Service

Create `/etc/systemd/system/adbpg-mcp-oauth-proxy.service`:

```ini
[Unit]
Description=AnalyticDB PostgreSQL MCP OAuth Proxy
After=network-online.target adbpg-mcp-backend.service
Wants=network-online.target
Requires=adbpg-mcp-backend.service

[Service]
Type=simple
User=adbpgmcp
Group=adbpgmcp
WorkingDirectory=/opt/adbpg-mcp-server
EnvironmentFile=/etc/adbpg-mcp/oauth-proxy.env
ExecStart=/opt/adbpg-mcp-server/.venv/bin/adbpg-oauth-proxy --host 127.0.0.1 --port 3001
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

Enable and start both services:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now adbpg-mcp-backend.service
sudo systemctl enable --now adbpg-mcp-oauth-proxy.service
```

Check service status and logs:

```bash
sudo systemctl status adbpg-mcp-backend.service
sudo systemctl status adbpg-mcp-oauth-proxy.service
sudo journalctl -u adbpg-mcp-backend.service -f
sudo journalctl -u adbpg-mcp-oauth-proxy.service -f
```

## 6. Configure the HTTPS Reverse Proxy

Claude.ai must reach the MCP server through a public HTTPS URL. The example below uses Nginx for `mcp.example.com`.

Make sure your domain's DNS `A`/`AAAA` record already points to this server, and that ports 80 and 443 are open, before requesting a certificate.

First create the site as an **HTTP-only** reverse proxy. Certbot will add the TLS configuration in the next step. Create `/etc/nginx/sites-available/adbpg-mcp.conf`:

```nginx
server {
    listen 80;
    server_name mcp.example.com;

    location / {
        proxy_pass http://127.0.0.1:3001;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;

        proxy_buffering off;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
```

Enable the site:

```bash
sudo ln -s /etc/nginx/sites-available/adbpg-mcp.conf /etc/nginx/sites-enabled/adbpg-mcp.conf
sudo nginx -t
sudo systemctl reload nginx
```

Now obtain the certificate with the Nginx plugin. This edits the site to add the `443 ssl` server block, sets up the HTTP→HTTPS redirect, and installs an automatic renewal timer that reloads Nginx (unlike `--standalone`, it does not need port 80 to be free, so unattended renewals keep working):

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d mcp.example.com --redirect
```

Verify that automatic renewal works:

```bash
sudo systemctl list-timers | grep certbot
sudo certbot renew --dry-run
```

After Certbot finishes, the `location /` block above lives inside the new `443 ssl` server block. If you edit it later, keep the `proxy_*` headers intact and re-run `sudo nginx -t && sudo systemctl reload nginx`.

## 7. Configure the OAuth Provider for Claude.ai

In your OAuth provider, create a client for Claude.ai:

- Client type: confidential web application.
- Grant: Authorization Code.
- PKCE: enabled, if your provider supports it.
- Redirect URI: use the redirect URI shown by Claude.ai during connector setup.
- Scope: `adbpg:mcp`, if you use `OAUTH_REQUIRED_SCOPES`.
- Audience/resource: `https://mcp.example.com/mcp`, if your provider supports audience or resource indicators.

Enter these values in Claude.ai:

- MCP server URL: `https://mcp.example.com/mcp`
- OAuth Client ID: the client ID created for Claude.ai
- OAuth Client Secret: the client secret created for Claude.ai
- Scopes: leave empty for the first connection; set `adbpg:mcp` only after you enable `OAUTH_REQUIRED_SCOPES`

The proxy also needs credentials for token introspection. Some providers allow you to reuse the same client configured in Claude.ai, but production deployments should use a separate introspection or resource-server client when the provider supports it.

## 8. Smoke Tests

Check the protected resource metadata:

```bash
curl -i https://mcp.example.com/.well-known/oauth-protected-resource/mcp
```

Expected response body:

```json
{
  "resource": "https://mcp.example.com/mcp",
  "authorization_servers": ["https://issuer.example.com"],
  "bearer_methods_supported": ["header"],
  "resource_name": "AnalyticDB PostgreSQL MCP Server"
}
```

The `scopes_supported` field only appears once you set `OAUTH_REQUIRED_SCOPES`.

Check the unauthenticated challenge:

```bash
curl -i https://mcp.example.com/mcp
```

Expected response:

```http
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Bearer resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp"
```

Check with a valid access token:

```bash
curl -i https://mcp.example.com/mcp \
  -H "Authorization: Bearer <access-token>"
```

If the token is valid, the proxy forwards the request to the MCP backend.

## 9. Operations

Restart services (also required after editing the `.env` files, since `systemd` only reads them at start):

```bash
sudo systemctl restart adbpg-mcp-backend.service adbpg-mcp-oauth-proxy.service
```

View recent logs:

```bash
sudo journalctl -u adbpg-mcp-backend.service --since "1 hour ago"
sudo journalctl -u adbpg-mcp-oauth-proxy.service --since "1 hour ago"
```

Update the application:

```bash
sudo -H -u adbpgmcp sh -c 'cd /opt/adbpg-mcp-server && git pull && /usr/local/bin/uv sync --python 3.11'
sudo systemctl restart adbpg-mcp-backend.service adbpg-mcp-oauth-proxy.service
```
