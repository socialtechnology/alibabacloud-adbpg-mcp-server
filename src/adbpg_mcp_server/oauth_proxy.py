import argparse
import base64
import logging
import os
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import jwt
import uvicorn
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route


logger = logging.getLogger("ADBPG MCP OAuth Proxy")

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}

REQUEST_HEADERS_TO_DROP = HOP_BY_HOP_HEADERS | {"host", "authorization", "content-length"}
RESPONSE_HEADERS_TO_DROP = HOP_BY_HOP_HEADERS | {"content-length"}


class OAuthValidationError(PermissionError):
    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.status_code = status_code


class _OAuthProxyBase:
    """Reverse proxy that authenticates requests before forwarding to the MCP backend.

    Subclasses implement ``_validate_token`` with a concrete token-validation
    strategy (RFC 7662 introspection or local JWT/JWKS verification).
    """

    def __init__(
        self,
        authorization_server_issuer: str,
        backend_url: str,
        backend_auth_token: str | None,
        public_resource_url: str | None,
        required_scopes: set[str],
        expected_audience: str | None,
        cache_seconds: int,
        resource_name: str,
    ):
        # Raw issuer is used for JWT ``iss`` verification (Auth0 keeps a trailing
        # slash), the stripped form is only for display in the metadata document.
        self.issuer = authorization_server_issuer
        self.authorization_server_issuer = authorization_server_issuer.rstrip("/")
        self.backend_url = backend_url.rstrip("/")
        self.backend_auth_token = backend_auth_token
        self.public_resource_url = public_resource_url.rstrip("/") if public_resource_url else None
        self.required_scopes = required_scopes
        self.expected_audience = expected_audience
        self.cache_seconds = cache_seconds
        self.resource_name = resource_name
        self._token_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._client = httpx.AsyncClient(timeout=None)

    async def close(self) -> None:
        await self._client.aclose()

    async def _validate_token(self, token: str) -> dict[str, Any]:
        raise NotImplementedError

    def _check_scopes(self, payload: dict[str, Any]) -> None:
        if not self.required_scopes:
            return
        token_scopes = set(str(payload.get("scope", "")).split())
        # Auth0 RBAC surfaces granted permissions in a ``permissions`` array.
        token_scopes |= set(payload.get("permissions") or [])
        missing = self.required_scopes - token_scopes
        if missing:
            raise OAuthValidationError(
                f"Missing required OAuth scopes: {', '.join(sorted(missing))}",
                status_code=403,
            )

    def _cache_payload(self, token: str, payload: dict[str, Any], now: float) -> None:
        expires_in = (
            int(payload.get("exp", 0)) - int(time.time()) if payload.get("exp") else self.cache_seconds
        )
        ttl = max(0, min(self.cache_seconds, expires_in))
        if ttl > 0:
            self._token_cache[token] = (now + ttl, payload)

    async def validate_token(self, token: str) -> dict[str, Any]:
        now = time.monotonic()
        cached = self._token_cache.get(token)
        if cached and cached[0] > now:
            return cached[1]

        # Drop expired entries so the cache does not grow unbounded over time.
        expired = [key for key, (expiry, _) in self._token_cache.items() if expiry <= now]
        for key in expired:
            del self._token_cache[key]

        payload = await self._validate_token(token)
        self._check_scopes(payload)
        self._cache_payload(token, payload, now)
        return payload

    def _resource_url(self, request: Request) -> str:
        if self.public_resource_url:
            return self.public_resource_url

        forwarded_proto = request.headers.get("x-forwarded-proto")
        forwarded_host = request.headers.get("x-forwarded-host")
        scheme = forwarded_proto.split(",")[0].strip() if forwarded_proto else request.url.scheme
        host = forwarded_host.split(",")[0].strip() if forwarded_host else request.headers["host"]
        return f"{scheme}://{host}/mcp"

    def _metadata_url(self, request: Request) -> str:
        resource_url = self._resource_url(request)
        parsed = urlsplit(resource_url)
        metadata_path = "/.well-known/oauth-protected-resource"
        if parsed.path and parsed.path != "/":
            metadata_path += parsed.path.rstrip("/")
        return urlunsplit((parsed.scheme, parsed.netloc, metadata_path, "", ""))

    def _auth_challenge(self, request: Request) -> dict[str, str]:
        return {
            "WWW-Authenticate": f'Bearer resource_metadata="{self._metadata_url(request)}"',
            "Cache-Control": "no-store",
        }

    def unauthorized(self, request: Request, message: str, status_code: int = 401) -> JSONResponse:
        return JSONResponse(
            {"error": message},
            status_code=status_code,
            headers=self._auth_challenge(request),
        )

    async def metadata(self, request: Request) -> JSONResponse:
        metadata: dict[str, Any] = {
            "resource": self._resource_url(request),
            "authorization_servers": [self.authorization_server_issuer],
            "bearer_methods_supported": ["header"],
            "resource_name": self.resource_name,
        }
        if self.required_scopes:
            metadata["scopes_supported"] = sorted(self.required_scopes)
        return JSONResponse(metadata, headers={"Cache-Control": "max-age=300"})

    async def handle(self, request: Request) -> StreamingResponse | JSONResponse:
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return self.unauthorized(request, "Missing OAuth bearer token")

        try:
            await self.validate_token(auth_header[7:])
        except OAuthValidationError as exc:
            return self.unauthorized(request, str(exc), exc.status_code)
        except Exception:
            logger.exception("Unexpected OAuth validation error")
            return self.unauthorized(request, "OAuth validation error")

        path = request.path_params.get("path", "")
        target_url = f"{self.backend_url}/{path}" if path else self.backend_url
        if request.url.query:
            target_url = f"{target_url}?{request.url.query}"

        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in REQUEST_HEADERS_TO_DROP
        }
        if self.backend_auth_token:
            headers["Authorization"] = f"Bearer {self.backend_auth_token}"

        upstream_request = self._client.build_request(
            request.method,
            target_url,
            headers=headers,
            content=request.stream(),
        )
        try:
            upstream_response = await self._client.send(upstream_request, stream=True)
        except httpx.HTTPError:
            logger.exception("Failed to proxy request to MCP backend")
            return JSONResponse({"error": "MCP backend is unavailable"}, status_code=502)

        response_headers = {
            key: value
            for key, value in upstream_response.headers.items()
            if key.lower() not in RESPONSE_HEADERS_TO_DROP
        }
        return StreamingResponse(
            upstream_response.aiter_raw(),
            status_code=upstream_response.status_code,
            headers=response_headers,
            background=BackgroundTask(upstream_response.aclose),
        )


class OAuthJwtProxy(_OAuthProxyBase):
    """Validate access tokens locally as JWTs signed by the authorization server.

    This is the recommended flow for Auth0 (and any OIDC provider that issues JWT
    access tokens): public signing keys are fetched from the JWKS endpoint and
    cached, so no network call is made to the authorization server per request.
    """

    def __init__(self, jwks_url: str, algorithms: list[str], **kwargs: Any):
        super().__init__(**kwargs)
        self.algorithms = algorithms or ["RS256"]
        # PyJWKClient fetches and caches the signing keys from the JWKS endpoint.
        self._jwks_client = jwt.PyJWKClient(jwks_url, cache_keys=True)

    def _decode(self, token: str) -> dict[str, Any]:
        signing_key = self._jwks_client.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=self.algorithms,
            audience=self.expected_audience,
            issuer=self.issuer or None,
            options={"require": ["exp", "iat"]},
        )

    async def _validate_token(self, token: str) -> dict[str, Any]:
        try:
            # get_signing_key_from_jwt / decode are blocking; run off the event loop.
            return await run_in_threadpool(self._decode, token)
        except jwt.PyJWTError as exc:
            logger.warning("JWT validation failed: %s", exc)
            raise OAuthValidationError("Invalid OAuth token") from exc


class OAuthIntrospectionProxy(_OAuthProxyBase):
    """Validate access tokens via an RFC 7662 introspection endpoint.

    Note: Auth0 does not expose a standard introspection endpoint for access
    tokens — use :class:`OAuthJwtProxy` (set ``OAUTH_JWKS_URL``) with Auth0.
    """

    def __init__(
        self,
        introspection_url: str,
        oauth_client_id: str,
        oauth_client_secret: str,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self.introspection_url = introspection_url
        self.oauth_client_id = oauth_client_id
        self.oauth_client_secret = oauth_client_secret

    async def _validate_token(self, token: str) -> dict[str, Any]:
        auth_value = base64.b64encode(
            f"{self.oauth_client_id}:{self.oauth_client_secret}".encode("utf-8")
        ).decode("ascii")
        response = await self._client.post(
            self.introspection_url,
            data={"token": token},
            headers={
                "Authorization": f"Basic {auth_value}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            timeout=10.0,
        )
        if response.status_code != 200:
            logger.warning("OAuth introspection failed with status %s", response.status_code)
            raise OAuthValidationError("Token introspection failed")

        payload = response.json()
        if not payload.get("active"):
            raise OAuthValidationError("Inactive OAuth token")

        if self.expected_audience:
            audience = payload.get("aud")
            if isinstance(audience, str):
                valid_audience = audience == self.expected_audience
            elif isinstance(audience, list):
                valid_audience = self.expected_audience in audience
            else:
                valid_audience = False
            if not valid_audience:
                raise OAuthValidationError("Invalid OAuth token audience")

        return payload


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"{name} is required")
    return value


def _required_env_any(primary: str, fallback: str) -> str:
    value = os.getenv(primary) or os.getenv(fallback)
    if not value:
        raise ValueError(f"{primary} or {fallback} is required")
    return value


def create_app() -> Starlette:
    required_scopes = {
        scope.strip()
        for scope in os.getenv("OAUTH_REQUIRED_SCOPES", "").replace(",", " ").split()
        if scope.strip()
    }
    common = dict(
        authorization_server_issuer=_required_env("OAUTH_AUTHORIZATION_SERVER_ISSUER"),
        backend_url=os.getenv("MCP_BACKEND_URL", "http://127.0.0.1:3000/mcp"),
        backend_auth_token=os.getenv("MCP_AUTH_TOKEN"),
        public_resource_url=os.getenv("MCP_PUBLIC_URL"),
        required_scopes=required_scopes,
        expected_audience=os.getenv("OAUTH_EXPECTED_AUDIENCE"),
        cache_seconds=int(os.getenv("OAUTH_TOKEN_CACHE_SECONDS", "30")),
        resource_name=os.getenv("MCP_RESOURCE_NAME", "AnalyticDB PostgreSQL MCP Server"),
    )

    # Prefer local JWT/JWKS validation (required for Auth0); fall back to RFC 7662
    # introspection when an introspection endpoint is configured instead.
    jwks_url = os.getenv("OAUTH_JWKS_URL")
    if jwks_url:
        algorithms = [
            algorithm.strip()
            for algorithm in os.getenv("OAUTH_ALGORITHMS", "RS256").replace(",", " ").split()
            if algorithm.strip()
        ]
        proxy: _OAuthProxyBase = OAuthJwtProxy(
            jwks_url=jwks_url,
            algorithms=algorithms,
            **common,
        )
    else:
        proxy = OAuthIntrospectionProxy(
            introspection_url=_required_env("OAUTH_INTROSPECTION_URL"),
            oauth_client_id=_required_env_any("OAUTH_INTROSPECTION_CLIENT_ID", "OAUTH_CLIENT_ID"),
            oauth_client_secret=_required_env_any(
                "OAUTH_INTROSPECTION_CLIENT_SECRET", "OAUTH_CLIENT_SECRET"
            ),
            **common,
        )

    async def shutdown() -> None:
        await proxy.close()

    return Starlette(
        debug=False,
        routes=[
            Route("/.well-known/oauth-protected-resource", proxy.metadata, methods=["GET"]),
            Route("/.well-known/oauth-protected-resource/{path:path}", proxy.metadata, methods=["GET"]),
            Route("/mcp", proxy.handle, methods=["GET", "POST", "DELETE", "PUT", "PATCH", "OPTIONS"]),
            Route("/mcp/{path:path}", proxy.handle, methods=["GET", "POST", "DELETE", "PUT", "PATCH", "OPTIONS"]),
        ],
        on_shutdown=[shutdown],
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="OAuth reverse proxy for adbpg-mcp-server")
    parser.add_argument("--host", default=os.getenv("OAUTH_PROXY_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("OAUTH_PROXY_PORT", "3001")))
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    uvicorn.run(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
