"""ASGI middleware enforcing the access token on non-loopback requests.

The policy itself lives in ``access_token`` and is pure; this is only the part
that has to know about HTTP. Keeping them apart is what lets the security
properties be tested without a running server.
"""

from __future__ import annotations

import logging

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from . import access_token

logger = logging.getLogger(__name__)


class AccessTokenMiddleware(BaseHTTPMiddleware):
    """Refuses non-local requests that do not carry the shared token.

    Loopback is exempt, so a normal desktop install never sees this. The token
    is resolved once at construction: it is created on first run and does not
    change while the process lives.
    """

    def __init__(self, app, token: str | None):
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next):
        client_host = request.client.host if request.client else None
        authorized = access_token.is_authorized(
            client_host=client_host,
            method=request.method,
            authorization=request.headers.get(access_token.HEADER),
            expected=self._token,
        )
        if authorized:
            return await call_next(request)

        # Log the source and the path, never the presented credential — a
        # rejected token is still a secret, and logs travel.
        logger.warning(
            "Refused %s %s from %s: missing or invalid access token",
            request.method,
            request.url.path,
            client_host or "unknown",
        )
        return JSONResponse(
            status_code=401,
            content={
                "detail": (
                    "This Voicebox server requires an access token for "
                    "non-local requests. Send it as 'Authorization: Bearer "
                    "<token>'. The token is in 'access-token' in the server's "
                    "data directory."
                )
            },
            headers={"WWW-Authenticate": "Bearer"},
        )
