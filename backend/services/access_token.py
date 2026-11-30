"""Shared-secret access control for non-loopback requests.

Voicebox binds 127.0.0.1 by default, where anything that can reach the socket
can already read this machine's files — a token there would be ceremony. Remote
Mode binds 0.0.0.0 so a GPU box or a phone can reach it, and at that point the
whole API, including the microphone-fed capture endpoints and the model store,
is open to anyone who can route to the port. The docs say "use a firewall or a
VPN", which is advice, not a control.

The rule this module implements:

* **Loopback is exempt.** Existing local installs keep working with no
  configuration, which is the only way this can ship without breaking everyone.
* **Everything else needs the token, and fails closed.** If the server is
  reachable from outside and no token has been configured, non-local requests
  are refused rather than allowed. An unconfigured remote deployment is the
  dangerous case, so it must not be the permissive one.

The token is a bearer secret: it is equivalent to a password for the whole API.
It is compared in constant time, never logged, and stored 0600.
"""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
import stat
from pathlib import Path

TOKEN_BYTES = 32
TOKEN_FILENAME = "access-token"
HEADER = "authorization"
BEARER_PREFIX = "bearer "

# Requests that must not be challenged, or the browser client breaks before it
# can present a token: CORS preflight carries no Authorization header by design.
EXEMPT_METHODS = frozenset({"OPTIONS"})


def is_loopback(host: str | None) -> bool:
    """True when a request came from this machine.

    Handles the forms a server actually sees: ``127.0.0.1``, ``::1``, the
    IPv4-mapped ``::ffff:127.0.0.1``, and the literal ``localhost`` that some
    ASGI servers report when a unix socket or test client is in play.
    """
    if not host:
        return False
    candidate = host.strip()
    if not candidate:
        return False
    if candidate.lower() == "localhost":
        return True
    # Strip a zone index (fe80::1%en0) and brackets ([::1]) before parsing.
    candidate = candidate.split("%", 1)[0].strip("[]")
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    # ::ffff:127.0.0.1 is loopback wearing an IPv6 hat.
    mapped = getattr(address, "ipv4_mapped", None)
    return bool(mapped and mapped.is_loopback)


def extract_token(authorization: str | None) -> str | None:
    """Pull the bearer token out of an Authorization header."""
    if not authorization:
        return None
    value = authorization.strip()
    if len(value) <= len(BEARER_PREFIX):
        return None
    if value[: len(BEARER_PREFIX)].lower() != BEARER_PREFIX:
        return None
    token = value[len(BEARER_PREFIX):].strip()
    return token or None


def verify(provided: str | None, expected: str | None) -> bool:
    """Constant-time token comparison.

    Returns False when either side is missing: an unset expected token must
    never authorise a request, which is what makes the remote-without-config
    case fail closed.
    """
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided, expected)


def is_authorized(client_host: str | None,
                  method: str,
                  authorization: str | None,
                  expected: str | None) -> bool:
    """Whether a request may proceed.

    Pure, so the policy can be tested without standing up a server.
    """
    if method.upper() in EXEMPT_METHODS:
        return True
    if is_loopback(client_host):
        return True
    return verify(extract_token(authorization), expected)


def generate() -> str:
    """A fresh token. URL-safe so it survives being pasted into a config."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_path(data_dir: str | os.PathLike[str]) -> Path:
    return Path(data_dir) / TOKEN_FILENAME


def load_or_create(data_dir: str | os.PathLike[str]) -> str:
    """Read the token, creating one on first run.

    Written 0600 and re-chmodded on read: a token that is world-readable is a
    token every account on the machine has.
    """
    path = token_path(data_dir)
    if path.exists():
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            _restrict(path)
            return existing

    token = generate()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Create with the right mode from the start rather than widening then
    # narrowing, so there is no window where it is readable.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token)
    _restrict(path)
    return token


def _restrict(path: Path) -> None:
    try:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        # Best effort: a filesystem that cannot represent the mode (a Windows
        # share, say) should not stop the server from starting.
        pass
