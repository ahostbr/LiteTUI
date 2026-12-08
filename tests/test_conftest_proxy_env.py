"""C1: an inherited NO_PROXY must not be able to kill the suite.

httpx (0.28) turns EVERY NO_PROXY entry into an `all://*<entry>` URL pattern,
and a BRACKETED IPv6 literal does not parse there -- `InvalidURL: Invalid
port: ':1]'` -- which kills every `httpx.Client(trust_env=True)` in the
process, i.e. the ~94% of tests that construct the app. The seat's inherited
value was `localhost,127.0.0.1,::1,[::1]`: the bare `::1` is the VALID
currency (httpx re-brackets it itself into `all://[::1]`), the bracketed
twin is not. conftest sanitizes at import; these tests pin the rule and the
client-building property it exists for.

The injector that EMITS the bracketed form is a separate question, deliberately
left open by the review (it lives in the launcher/LiteSuite, not here).
"""
import os

import httpx
import pytest
from conftest import _apply_proxy_env_hygiene, _sanitize_no_proxy

SEAT_VALUE = "localhost,127.0.0.1,::1,[::1]"


def test_bracketed_ipv6_loses_its_brackets():
    assert _sanitize_no_proxy("[::1]") == "::1"
    assert _sanitize_no_proxy("[2001:db8::1]") == "2001:db8::1"
    assert _sanitize_no_proxy(SEAT_VALUE) == "localhost,127.0.0.1,::1,::1"


def test_everything_else_passes_through():
    for value in ("", "localhost", "localhost,127.0.0.1", "*",
                  ".example.com,.internal", "localhost:8080",
                  "[not-an-address]", "[:::]"):
        # Not a valid bracketed IPv6 literal: left exactly as it came, for
        # httpx to complain about loudly if it ever is one.
        assert _sanitize_no_proxy(value) == value


def test_the_seat_value_no_longer_kills_the_client(monkeypatch):
    """The property the whole fix exists for: with the inherited value in the
    environment, a trust_env client BUILDS -- and the IPv6 localhost bypass
    survives, re-bracketed by httpx itself."""
    monkeypatch.setenv("no_proxy", SEAT_VALUE)
    monkeypatch.setenv("NO_PROXY", SEAT_VALUE)
    _apply_proxy_env_hygiene()
    client = httpx.Client(trust_env=True)
    patterns = sorted(str(pattern.pattern) for pattern in client._mounts)
    assert "all://[::1]" in patterns, patterns
    assert "all://localhost" in patterns and "all://127.0.0.1" in patterns, patterns


def test_a_healthy_environment_is_untouched(monkeypatch):
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1")
    before = dict(os.environ)
    _apply_proxy_env_hygiene()
    assert os.environ["no_proxy"] == "localhost,127.0.0.1"
    assert dict(os.environ) == before  # no variable added, removed or rewritten


@pytest.mark.parametrize("name", ["no_proxy", "NO_PROXY"])
def test_both_spellings_are_hygienized(monkeypatch, name):
    other = "NO_PROXY" if name == "no_proxy" else "no_proxy"
    monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "[::1]")
    _apply_proxy_env_hygiene()
    assert os.environ[name] == "::1"