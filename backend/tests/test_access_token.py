"""Tests for non-loopback access control.

The property that matters most is the fail-closed one: a server reachable from
outside with no token configured must refuse remote requests. Getting that
backwards would silently expose the whole API, which is the exact situation
this exists to prevent.
"""

import os
import stat
import tempfile

from backend.services.access_token import (
    BEARER_PREFIX,
    extract_token,
    generate,
    is_authorized,
    is_loopback,
    load_or_create,
    token_path,
    verify,
)


# --- Recognising this machine ----------------------------------------------------


def test_ipv4_loopback_is_local():
    assert is_loopback("127.0.0.1")
    assert is_loopback("127.0.0.53")  # the whole 127/8 block


def test_ipv6_loopback_is_local():
    assert is_loopback("::1")
    assert is_loopback("[::1]")


def test_ipv4_mapped_loopback_is_local():
    """::ffff:127.0.0.1 is loopback wearing an IPv6 hat."""
    assert is_loopback("::ffff:127.0.0.1")


def test_localhost_literal_is_local():
    assert is_loopback("localhost")
    assert is_loopback("LOCALHOST")


def test_a_zone_index_does_not_confuse_it():
    assert is_loopback("::1%lo0")


def test_real_addresses_are_not_local():
    assert not is_loopback("192.168.1.50")
    assert not is_loopback("10.0.0.1")
    assert not is_loopback("8.8.8.8")
    assert not is_loopback("2001:4860:4860::8888")


def test_missing_or_junk_hosts_are_not_local():
    """Unknown provenance must never read as trusted."""
    assert not is_loopback(None)
    assert not is_loopback("")
    assert not is_loopback("   ")
    assert not is_loopback("not-an-address")
    # A hostname that merely contains "localhost" is not localhost.
    assert not is_loopback("localhost.evil.example")


# --- Header parsing ---------------------------------------------------------------


def test_bearer_token_is_extracted():
    assert extract_token("Bearer abc123") == "abc123"


def test_scheme_matching_is_case_insensitive():
    assert extract_token("bearer abc") == "abc"
    assert extract_token("BEARER abc") == "abc"


def test_malformed_headers_yield_nothing():
    for header in (None, "", "   ", "Bearer", "Bearer   ", "Basic abc", "abc"):
        assert extract_token(header) is None


# --- Comparison ---------------------------------------------------------------------


def test_matching_tokens_verify():
    assert verify("secret", "secret")


def test_mismatched_tokens_do_not():
    assert not verify("secret", "other")


def test_missing_either_side_fails():
    """An unset expected token must never authorise anything."""
    assert not verify(None, "secret")
    assert not verify("secret", None)
    assert not verify(None, None)
    assert not verify("", "")


# --- The policy -----------------------------------------------------------------------


def test_local_requests_need_no_token():
    """Existing local installs must keep working with zero configuration."""
    assert is_authorized("127.0.0.1", "POST", None, None)
    assert is_authorized("::1", "GET", None, "a-token")


def test_remote_without_a_configured_token_is_refused():
    """The fail-closed case: reachable from outside, nothing configured."""
    assert not is_authorized("192.168.1.50", "POST", None, None)
    assert not is_authorized("192.168.1.50", "POST", "Bearer anything", None)


def test_remote_with_the_wrong_token_is_refused():
    assert not is_authorized("192.168.1.50", "POST", "Bearer wrong", "right")


def test_remote_with_the_right_token_is_allowed():
    assert is_authorized("192.168.1.50", "POST", "Bearer right", "right")


def test_remote_without_a_header_is_refused():
    assert not is_authorized("192.168.1.50", "GET", None, "right")


def test_preflight_is_never_challenged():
    """CORS preflight carries no Authorization header by design."""
    assert is_authorized("192.168.1.50", "OPTIONS", None, "right")
    assert is_authorized("192.168.1.50", "options", None, None)


def test_an_unknown_client_host_is_treated_as_remote():
    """If provenance cannot be established, require the token."""
    assert not is_authorized(None, "POST", None, "right")
    assert is_authorized(None, "POST", "Bearer right", "right")


# --- Token material --------------------------------------------------------------------


def test_generated_tokens_are_long_and_unique():
    first, second = generate(), generate()
    assert first != second
    assert len(first) >= 32


def test_generated_tokens_survive_a_header_round_trip():
    token = generate()
    assert extract_token(BEARER_PREFIX + token) == token


def test_token_is_created_once_and_reused():
    with tempfile.TemporaryDirectory() as tmp:
        first = load_or_create(tmp)
        second = load_or_create(tmp)
        assert first == second


def test_token_file_is_not_world_readable():
    """A world-readable token is a token every account on the box has."""
    with tempfile.TemporaryDirectory() as tmp:
        load_or_create(tmp)
        mode = os.stat(token_path(tmp)).st_mode
        assert not mode & stat.S_IRGRP
        assert not mode & stat.S_IROTH
        assert mode & stat.S_IRUSR


def test_an_existing_loose_token_file_is_tightened():
    with tempfile.TemporaryDirectory() as tmp:
        path = token_path(tmp)
        path.write_text("pre-existing", encoding="utf-8")
        path.chmod(0o644)

        assert load_or_create(tmp) == "pre-existing"
        mode = os.stat(path).st_mode
        assert not mode & stat.S_IROTH


def test_an_empty_token_file_is_replaced():
    with tempfile.TemporaryDirectory() as tmp:
        token_path(tmp).write_text("   \n", encoding="utf-8")
        assert load_or_create(tmp).strip()
