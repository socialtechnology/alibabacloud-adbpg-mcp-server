# AnalyticDB PostgreSQL MCP Server

AnalyticDB PostgreSQL MCP Server serves as a universal interface between AI Agents and AnalyticDB PostgreSQL databases. It enables seamless communication between AI Agents and AnalyticDB PostgreSQL, helping AI Agents retrieve database metadata and execute SQL operations.

## Installation

You can set up the server either from the source code for development or by installing it from PyPI for direct use.

### Option 1: From Source (for Development)

This method is recommended if you want to modify or contribute to the server.

```shell
# 1. Clone the repository
git clone https://github.com/aliyun/alibabacloud-adbpg-mcp-server.git
cd alibabacloud-adbpg-mcp-server

# 2. Create and activate a virtual environment using uv
uv venv .venv
source .venv/bin/activate  # On Linux/macOS
# .\.venv\Scripts\activate  # On Windows

# 3. Install the project in editable mode
uv pip install -e .
```

### Option 2: From PyPI (for Production/Usage)

This is the simplest way to install the server for direct use within your projects.

```shell
pip install adbpg-mcp-server
```

## Running the Server

The server can be run in two transport modes: `stdio` (default) for integration with MCP clients, and `http` for direct API access or debugging.

Make sure you have set up the required [Environment Variables](#environment-variables) before running the server.

### Stdio Mode (Default)

This is the standard mode for communication with an MCP client.

```bash
# Run using the default transport (stdio)
uv run adbpg-mcp-server

# Or explicitly specify the transport
uv run adbpg-mcp-server --transport stdio
```

### Streamable-HTTP Mode

This mode exposes an HTTP server, which is useful for testing, debugging, or direct integration via REST APIs.

```bash
# Run the server in HTTP mode on the default host and port (127.0.0.1:3001)
uv run adbpg-mcp-server --transport http

# Specify a custom host and port with authentication
uv run adbpg-mcp-server --transport http --host 0.0.0.0 --port 3001 --auth-token your-secret-token
```

> **Security:** When binding to `0.0.0.0` or any network-accessible address, always set an authentication token via `--auth-token` or the `MCP_AUTH_TOKEN` environment variable. Without a token, the `/mcp` endpoint is open to unauthenticated access. Clients must include the `Authorization: Bearer <token>` header in all requests.

### OAuth Reverse Proxy for Claude.ai and HTTP Mode

This repository also includes an optional OAuth reverse proxy. Use it when a remote MCP client, such as Claude.ai, authenticates with OAuth while the MCP backend remains protected by a private static `MCP_AUTH_TOKEN`.

The proxy validates access tokens in one of two modes:

- **JWT / JWKS (recommended, and required for Auth0):** set `OAUTH_JWKS_URL`. Tokens are verified locally against the provider's public keys, with no per-request call to the provider. See the Auth0 example below.
- **RFC 7662 introspection:** leave `OAUTH_JWKS_URL` unset and configure `OAUTH_INTROSPECTION_URL` with introspection client credentials. Use only for opaque tokens; Auth0 does not support this for access tokens.

The proxy implements the MCP OAuth resource-server pieces needed by remote HTTP clients:

- `/.well-known/oauth-protected-resource/mcp`
- `WWW-Authenticate: Bearer resource_metadata="..."`
- OAuth bearer token validation through JWT/JWKS verification or an introspection endpoint
- Forwarding valid requests to the internal MCP backend with `MCP_AUTH_TOKEN`

Run the MCP backend on loopback only:

```bash
export MCP_AUTH_TOKEN="internal-mcp-token"
uv run adbpg-mcp-server --transport http --host 127.0.0.1 --port 3001
```

Run the OAuth proxy in front of it:

```bash
export MCP_PUBLIC_URL="https://mcp.example.com/mcp"
export MCP_BACKEND_URL="http://127.0.0.1:3001/mcp"
export MCP_AUTH_TOKEN="internal-mcp-token"
export OAUTH_AUTHORIZATION_SERVER_ISSUER="https://issuer.example.com"
export OAUTH_INTROSPECTION_URL="https://issuer.example.com/oauth2/introspect"
export OAUTH_INTROSPECTION_CLIENT_ID="proxy-introspection-client-id"
export OAUTH_INTROSPECTION_CLIENT_SECRET="proxy-introspection-client-secret"

# Optional hardening
export OAUTH_REQUIRED_SCOPES="adbpg:mcp"
export OAUTH_EXPECTED_AUDIENCE="https://mcp.example.com/mcp"

uv run adbpg-oauth-proxy --host 0.0.0.0 --port 3000
```

#### Auth0 (JWT access tokens)

For Auth0 — and any provider that issues JWT access tokens — use the JWT/JWKS mode instead of introspection. The proxy fetches Auth0's public signing keys from the JWKS endpoint and verifies each token locally:

```bash
export MCP_PUBLIC_URL="https://mcp.example.com/mcp"
export MCP_BACKEND_URL="http://127.0.0.1:3001/mcp"
export MCP_AUTH_TOKEN="internal-mcp-token"

# Auth0 issuer keeps the trailing slash.
export OAUTH_AUTHORIZATION_SERVER_ISSUER="https://YOUR_TENANT.us.auth0.com/"
export OAUTH_JWKS_URL="https://YOUR_TENANT.us.auth0.com/.well-known/jwks.json"
export OAUTH_ALGORITHMS="RS256"

# Required for the JWT path: Auth0 tokens always carry "aud", so the proxy
# rejects every token unless the expected audience is set. Use your Auth0 API
# Identifier (audience).
export OAUTH_EXPECTED_AUDIENCE="https://mcp.example.com/mcp"

# Optional: Auth0 RBAC permissions are checked here too.
# export OAUTH_REQUIRED_SCOPES="adbpg:mcp"

uv run adbpg-oauth-proxy --host 0.0.0.0 --port 3000
```

In Auth0, register the MCP server as an **API** (its Identifier becomes the audience) and have the Claude.ai connector request that audience. Unlike introspection, the JWT mode needs no provider credentials of its own — only the public JWKS URL.

 and use the redirect URI shown by Claude.ai during connector setup. Enable Authorization Code with PKCE if your provider has that option. Then enter these values in Claude.ai:

- MCP server URL: `https://mcp.example.com/mcp`
- OAuth Client ID: the Claude.ai OAuth client ID from your provider
- OAuth Client Secret: the Claude.ai OAuth client secret from your provider
- Scopes: `adbpg:mcp`, if you configured `OAUTH_REQUIRED_SCOPES`

The proxy's `OAUTH_INTROSPECTION_CLIENT_ID` and `OAUTH_INTROSPECTION_CLIENT_SECRET` are used to call the introspection endpoint. Some providers allow this to be the same OAuth client that Claude.ai uses, but a separate introspection/resource-server client is cleaner for production.

For manual testing, clients can first request an access token from the OAuth provider, then call the proxy:

```bash
ACCESS_TOKEN="$(
  curl -s -u "claude-oauth-client-id:claude-oauth-client-secret" \
    -d grant_type=client_credentials \
    -d scope=adbpg:mcp \
    https://issuer.example.com/oauth2/token |
  jq -r .access_token
)"

curl http://localhost:3000/mcp \
  -H "Authorization: Bearer ${ACCESS_TOKEN}"
```

The proxy validates the incoming OAuth bearer token through `OAUTH_INTROSPECTION_URL`. If the token is active and matches the optional scope/audience checks, the proxy forwards the request to the MCP backend with `Authorization: Bearer <MCP_AUTH_TOKEN>`.

> **Enable scope/audience checks last.** `OAUTH_REQUIRED_SCOPES` and `OAUTH_EXPECTED_AUDIENCE` are only enforced when set, and they are checked against the `scope` and `aud` fields returned by your provider's introspection endpoint. Many providers do not emit these fields by default, which would cause every otherwise-valid request to be rejected (`403`/`401`). Get the connection working **without** these variables first, then enable them once you have confirmed via `OAUTH_INTROSPECTION_URL` that your provider actually returns matching `scope`/`aud` claims.

## MCP Integration

To integrate this server with a parent MCP client, add the following configuration to the client's configuration file. The arguments in the `args` array will depend on the transport protocol you choose.

### Example for Stdio Transport 

```json
"mcpServers": {
  "adbpg-mcp-server": {
    "command": "uv",
    "args": [
      "run",
      "adbpg-mcp-server",
      "--transport",
      "stdio"
    ],
    "env": {
      "ADBPG_HOST": "host",
      "ADBPG_PORT": "port",
      "ADBPG_USER": "username",
      "ADBPG_PASSWORD": "password",
      "ADBPG_DATABASE": "database",
      "GRAPHRAG_API_KEY": "graphrag llm api key",
      "GRAPHRAG_BASE_URL": "graphrag llm base url",
      "GRAPHRAG_LLM_MODEL": "graphrag llm model name",
      "GRAPHRAG_EMBEDDING_MODEL": "graphrag embedding model name",
      "GRAPHRAG_EMBEDDING_API_KEY": "graphrag embedding api key",
      "GRAPHRAG_EMBEDDING_BASE_URL": "graphrag embedding url",
      "LLMEMORY_API_KEY": "llm memory api_key",
      "LLMEMORY_BASE_URL": "llm memory base_url",
      "LLMEMORY_LLM_MODEL": "llm memory model name",
      "LLMEMORY_EMBEDDING_MODEL": "llm memory embedding model name",
      "LLMEMORY_ENABLE_GRAPH": "enable graph engine for llm memory (Default: false)"
    }
  }
}
```
> **Note:** Since `stdio` is the default, you can optionally omit `"--transport", "stdio"` from the `args` array.

### Example for Streamable-HTTP Transport

```json
"mcpServers": {
  "adbpg-mcp-server": {
    "command": "uv",
    "args": [
      "run",
      "adbpg-mcp-server",
      "--transport",
      "http",
      "--port",
      "3001"
    ],
    "env": {
      "ADBPG_HOST": "host",
      "ADBPG_PORT": "port",
      "ADBPG_USER": "username",
      "ADBPG_PASSWORD": "password",
      "ADBPG_DATABASE": "database",
      "MCP_AUTH_TOKEN": "your-secret-token",
      "GRAPHRAG_API_KEY": "graphrag llm api key",
      "GRAPHRAG_BASE_URL": "graphrag llm base url",
      "GRAPHRAG_LLM_MODEL": "graphrag llm model name",
      "GRAPHRAG_EMBEDDING_MODEL": "graphrag embedding model name",
      "GRAPHRAG_EMBEDDING_API_KEY": "graphrag embedding api key",
      "GRAPHRAG_EMBEDDING_BASE_URL": "graphrag embedding url",
      "LLMEMORY_API_KEY": "llm memory api_key",
      "LLMEMORY_BASE_URL": "llm memory base_url",
      "LLMEMORY_LLM_MODEL": "llm memory model name",
      "LLMEMORY_EMBEDDING_MODEL": "llm memory embedding model name",
      "LLMEMORY_ENABLE_GRAPH": "enable graph engine for llm memory (Default: false)"
    }
  }
}
```


### Tools

* `execute_select_sql`: Execute SELECT SQL queries on the AnalyticDB PostgreSQL server
* `execute_dml_sql`: Execute DML (INSERT, UPDATE, DELETE) SQL queries on the AnalyticDB PostgreSQL server
* `execute_ddl_sql`: Execute DDL (CREATE, ALTER, DROP) SQL queries on the AnalyticDB PostgreSQL server
* `analyze_table`: Collect table statistics
* `explain_query`: Get query execution plan

* `adbpg_graphrag_upload`
    - **Description:** Upload a text file (with its name) and file content to graphrag to generate a knowledge graph.
    - **Parameters:**
        - `filename` (`text`): The name of the file to be uploaded.
        - `context` (`text`): The textual content of the file.

* `adbpg_graphrag_query`
    - **Description:** Query the graphrag using the specified query string and mode.
    - **Parameters:**
        - `query_str` (`text`): the query content.
        - `query_mode` (`text`): The query mode, choose from `[bypass, naive, local, global, hybrid, mix]`. If null, defaults to `mix`.

* `adbpg_graphrag.upload_decision_tree(context text, root_node text)`  
    - **Description:** Upload a decision tree with the specified `root_node`. If the `root_node` does not exist, a new decision tree will be created.
    - **Parameters:**
        - `context` (`text`): The textual representation of the decision tree.
        - `root_node` (`text`): The content of the root node.

* `adbpg_graphrag.append_decision_tree(context text, root_node_id text)`  
    - **Description:** Append a subtree to an existing decision tree at the node specified by `root_node_id`.
    - **Parameters:**
        - `context` (`text`): The textual representation of the subtree.
        - `root_node_id` (`text`): The ID of the node to which the subtree will be appended.

* `adbpg_graphrag.delete_decision_tree(root_node_entity text)`  
    - **Description:** Delete a sub-decision tree under the node specified by `root_node_entity`.
    - **Parameters:**
        - `root_node_entity` (`text`): The ID of the root node of the sub-decision tree to be deleted.




* `adbpg_llm_memory_add`
    - **Description:** Add LLM long memory.
    - **Parameters:**
        - `messages` (`json`): The name of the file to be uploaded.
        - `user_id` (`text`): The user id.
        - `run_id` (`text`): The run id.
        - `agent_id` (`text`): The agent id.
        - `metadata` (`json`): The metadata json(optional).
        - `memory_type` (`text`): The memory type(optional).
        - `prompt` (`text`): The prompt(optional).
        **Note:**  
        At least one of `user_id`, `run_id`, or `agent_id` should be provided.

* `adbpg_llm_memory_get_all`
    - **Description:** Retrieves all memory records associated with a specific user, run or agent.
    - **Parameters:**
        - `user_id` (`text`): User ID (optional). If provided, fetch all memories for this user.
        - `run_id` (`text`): Run ID (optional).
        - `agent_id` (`text`): Agent ID (optional). If provided, fetch all memories for this agent.
        **Note:**  
        At least one of `user_id`, `run_id`, or `agent_id` should be provided.

* `adbpg_llm_memory_search`
    - **Description:**  Retrieves memories relevant to the given query for a specific user, run, or agent.
    - **Parameters:**
        - `query` (`text`): The search query string.
        - `user_id` (`text`): User ID (optional). If provided, fetch all memories for this user.
        - `run_id` (`text`): Run ID (optional).
        - `agent_id` (`text`): Agent ID (optional). If provided, fetch all memories for this agent.
        - `filter` (`json`): Additional filter conditions in JSON format (optional).
        **Note:**  
        At least one of `user_id`, `run_id`, or `agent_id` should be provided.

* `adbpg_llm_memory_delete_all`:
    - **Description:** Delete all memory records associated with a specific user, run or agent.
    - **Parameters:**
        - `user_id` (`text`): User ID (optional). If provided, fetch all memories for this user.
        - `run_id` (`text`): Run ID (optional).
        - `agent_id` (`text`): Agent ID (optional). If provided, fetch all memories for this agent.
        **Note:**  
        At least one of `user_id`, `run_id`, or `agent_id` should be provided.

### Resources

#### Built-in Resources

* `adbpg:///schemas`: Get all schemas in the database

#### Resource Templates

* `adbpg:///{schema}/tables`: List all tables in a specific schema
* `adbpg:///{schema}/{table}/ddl`: Get table DDL
* `adbpg:///{schema}/{table}/statistics`: Show table statistics

## Environment Variables

MCP Server requires the following environment variables to connect to AnalyticDB PostgreSQL instance:

- `ADBPG_HOST`: Database host address
- `ADBPG_PORT`: Database port
- `ADBPG_USER`: Database username
- `ADBPG_PASSWORD`: Database password
- `ADBPG_DATABASE`: Database name

For HTTP transport mode, the following optional variable enables endpoint authentication:

- `MCP_AUTH_TOKEN`: Bearer token for HTTP endpoint authentication (can also be set via `--auth-token` CLI argument). **Strongly recommended** when binding to non-loopback addresses.

For the optional OAuth reverse proxy:

- `MCP_PUBLIC_URL`: Public MCP URL entered in Claude.ai, for example `https://mcp.example.com/mcp`.
- `OAUTH_AUTHORIZATION_SERVER_ISSUER`: OAuth authorization server issuer URL advertised to MCP clients.
- `OAUTH_INTROSPECTION_URL`: OAuth token introspection endpoint.
- `OAUTH_INTROSPECTION_CLIENT_ID`: OAuth client ID used by the proxy to call the introspection endpoint. `OAUTH_CLIENT_ID` is also accepted for backward compatibility.
- `OAUTH_INTROSPECTION_CLIENT_SECRET`: OAuth client secret used by the proxy to call the introspection endpoint. `OAUTH_CLIENT_SECRET` is also accepted for backward compatibility.
- `MCP_BACKEND_URL`: Internal MCP backend URL. Defaults to `http://127.0.0.1:3001/mcp`.
- `OAUTH_REQUIRED_SCOPES`: Optional space-separated or comma-separated scopes required on the access token.
- `OAUTH_EXPECTED_AUDIENCE`: Optional audience value required on the access token.
- `OAUTH_TOKEN_CACHE_SECONDS`: Optional introspection cache TTL. Defaults to `30`.
- `MCP_RESOURCE_NAME`: Optional display name in the OAuth protected resource metadata.

The following environment variables are optional. GraphRAG tools are enabled only when all `GRAPHRAG_*` variables are set, and LLM Memory tools only when the required `LLMEMORY_*` variables are set; otherwise those tools are disabled automatically.

GraphRAG:

- `GRAPHRAG_API_KEY`: API key for the GraphRAG LLM provider
- `GRAPHRAG_BASE_URL`: Base URL for the GraphRAG LLM endpoint
- `GRAPHRAG_LLM_MODEL`: GraphRAG LLM model name
- `GRAPHRAG_EMBEDDING_API_KEY`: API key for the GraphRAG embedding provider
- `GRAPHRAG_EMBEDDING_BASE_URL`: Base URL for the GraphRAG embedding endpoint
- `GRAPHRAG_EMBEDDING_MODEL`: GraphRAG embedding model name

LLM Memory:

- `LLMEMORY_API_KEY`: API key for the LLM Memory provider
- `LLMEMORY_BASE_URL`: Base URL for the LLM Memory endpoint
- `LLMEMORY_LLM_MODEL`: LLM Memory model name
- `LLMEMORY_EMBEDDING_MODEL`: LLM Memory embedding model name
- `LLMEMORY_ENABLE_GRAPH`: Enable the graph engine for LLM Memory (default: `false`)

Logging:

- `LOG_LEVEL`: Logging verbosity for the server and OAuth proxy (`DEBUG`, `INFO`, `WARNING`, `ERROR`). Defaults to `INFO`.


## Dependencies

*   Python 3.11 or higher
*   `uv` (for environment and package management)
