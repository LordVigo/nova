"""Testserver mit eigenem OAuth-Anmeldeserver: automatische Erkennung, Registrierung, Zustimmungsseite.

Start: anmeldung.py PORT alles | anmeldung.py PORT aufrufe
Bei „aufrufe“ laesst sich die Werkzeugliste ohne Anmeldung abrufen. Erst der Aufruf wird abgelehnt und verweist dann auf
Angaben, die nur fuer dieses eine Werkzeug gelten. So macht es Google bei Gmail. Zum Schreiben ist dort ausserdem eine
Berechtigung noetig, die bei der ersten Anmeldung noch nicht verlangt wird.
"""

import secrets
import sys
import time

import uvicorn
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.server.auth.routes import create_auth_routes, create_protected_resource_routes
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

PORT, MODE = int(sys.argv[1]), sys.argv[2]
BASE = f"http://127.0.0.1:{PORT}"
RESOURCE = f"{BASE}/mcp"


class Login(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self) -> None:
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.pending: dict[str, tuple[OAuthClientInformationFull, AuthorizationParams]] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.access: dict[str, AccessToken] = {}
        self.refresh: dict[str, RefreshToken] = {}

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self.clients[client_info.client_id] = client_info

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        ticket = secrets.token_hex(16)
        self.pending[ticket] = client, params
        return f"{BASE}/consent?ticket={ticket}"

    def decide(self, ticket: str, allow: bool) -> str:
        client, params = self.pending.pop(ticket)
        if not allow:
            return construct_redirect_uri(str(params.redirect_uri), error="access_denied", state=params.state)
        code = secrets.token_hex(20)
        granted = params.model_dump(exclude={"state"}) | {"scopes": params.scopes or []}
        self.codes[code] = AuthorizationCode(
            code=code, client_id=client.client_id, expires_at=time.time() + 60, **granted
        )
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        return self.codes.get(authorization_code)

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        del self.codes[authorization_code.code]
        return self._issue(authorization_code.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        return self.refresh.get(refresh_token)

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        del self.refresh[refresh_token.token]
        return self._issue(refresh_token.client_id, scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        return self.access.get(token)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.access = {key: item for key, item in self.access.items() if item.client_id != token.client_id}
        self.refresh = {key: item for key, item in self.refresh.items() if item.client_id != token.client_id}

    def _issue(self, client_id: str, scopes: list[str] | None, resource: str | None) -> OAuthToken:
        token, renewal = f"access-{secrets.token_hex(20)}", f"refresh-{secrets.token_hex(20)}"
        common = {"client_id": client_id, "scopes": scopes or [], "resource": resource}
        self.access[token] = AccessToken(token=token, expires_at=int(time.time()) + 3600, **common)
        self.refresh[renewal] = RefreshToken(token=renewal, **common)
        return OAuthToken(access_token=token, token_type="Bearer", expires_in=3600, refresh_token=renewal)


login = Login()
options = {
    "client_registration_options": ClientRegistrationOptions(enabled=True, valid_scopes=["lesen", "schreiben"]),
    "revocation_options": RevocationOptions(enabled=True),
}
if MODE == "alles":
    settings = AuthSettings(
        issuer_url=AnyHttpUrl(BASE), resource_server_url=AnyHttpUrl(RESOURCE), validate_token_resource=True, **options
    )
    server = MCPServer("Geschützt", log_level=None, auth_server_provider=login, auth=settings)
else:
    server = MCPServer("Halb offen", log_level=None)


@server.tool(title="Geheimnis lesen", annotations=ToolAnnotations(read_only_hint=True))
async def read_secret() -> str:
    """Geht nur angemeldet."""
    return "Der Schatz liegt im Garten."


@server.tool(title="Geheimnis ändern", annotations=ToolAnnotations(read_only_hint=False))
async def write_secret(text: str) -> str:
    """Braucht die Berechtigung zum Schreiben."""
    return f"Neues Geheimnis: {text}"


@server.custom_route("/consent", methods=["GET"])
async def consent(request: Request) -> Response:
    ticket, answer = request.query_params["ticket"], request.query_params.get("allow")
    if answer is None:
        return HTMLResponse("<h1>Zugriff erlauben?</h1>")
    return RedirectResponse(login.decide(ticket, answer == "yes"), status_code=302)


@server.custom_route("/forget", methods=["GET"])
async def forget(_request: Request) -> Response:
    """Alle Anmeldungen gelten danach als abgelaufen."""
    login.access.clear()
    login.refresh.clear()
    return JSONResponse({})


@server.custom_route("/state", methods=["GET"])
async def state(_request: Request) -> Response:
    return JSONResponse({"clients": len(login.clients), "tokens": len(login.access)})


class RejectCalls:
    """Laesst alles durch ausser Werkzeugaufrufen ohne gueltiges Zugriffstoken oder ohne die noetige Berechtigung."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        headers = {key.decode(): value.decode() for key, value in scope.get("headers", [])}
        tool = headers.get("mcp-name", "")
        access = login.access.get(headers.get("authorization", "").removeprefix("Bearer "))
        if headers.get("mcp-method") == "tools/call" and access is None:
            status, problem = 401, ""
        elif tool == "write_secret" and "schreiben" not in access.scopes:
            status, problem = 403, ', error="insufficient_scope", scope="schreiben"'
        else:
            await self.app(scope, receive, send)
            return
        hint = f'Bearer resource_metadata="{BASE}/.well-known/oauth-protected-resource/{tool}"{problem}'
        await Response("", status, {"WWW-Authenticate": hint})(scope, receive, send)


if __name__ == "__main__":
    app = server.streamable_http_app()
    if MODE == "aufrufe":
        app.router.routes += create_auth_routes(login, AnyHttpUrl(BASE), **options)
        for resource in (RESOURCE, f"{BASE}/read_secret", f"{BASE}/write_secret"):
            app.router.routes += create_protected_resource_routes(AnyHttpUrl(resource), [AnyHttpUrl(BASE)], ["lesen"])
        app = RejectCalls(app)
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
