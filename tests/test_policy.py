"""The access policy, stated as invariants over the source.

If one fails, the fix is almost never to edit the test: re-read "The rule that
is not negotiable" in CLAUDE.md.
"""

from __future__ import annotations

import io
import tokenize
from pathlib import Path

import httpx
import pytest

from sql_query_files.http import make_client

SRC = Path(__file__).resolve().parents[1] / "src" / "sql_query_files"
FORBIDDEN = [
    "create_proxy_configuration",
    "proxy=",
    "proxies=",
    "captcha",
    "playwright",
    "selenium",
    "undetected",
    "fake_useragent",
    "cloudscraper",
]


def _code_only(path: Path) -> str:
    tokens = tokenize.generate_tokens(io.StringIO(path.read_text()).readline)
    return " ".join(t.string for t in tokens if t.type not in (tokenize.COMMENT, tokenize.STRING)).lower()


@pytest.mark.parametrize("needle", FORBIDDEN)
def test_no_circumvention_tooling_in_src(needle: str) -> None:
    offenders = [p.name for p in SRC.rglob("*.py") if needle.replace("=", " =") in _code_only(p)]
    assert offenders == [], f"{needle!r} appears in {offenders}; see CLAUDE.md"


async def test_the_client_has_no_proxy_and_one_fixed_identity() -> None:
    async with make_client() as client:
        assert not client.cookies
        assert client.trust_env is False, "environment proxies would be honoured"
        assert getattr(client, "_mounts", {}) == {}, "a proxy mount was configured"


def test_only_http_py_sends_requests() -> None:
    senders = [
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if any(
            call in _code_only(p)
            for call in (
                "client . get (",
                "client . post (",
                "client . stream (",
                "httpx . get (",
                "httpx . post (",
            )
        )
    ]
    assert senders == ["http.py"]


def test_robots_txt_is_asked_before_every_website_download_and_hop() -> None:
    """sources.py must ask robots.txt, and check the answer, before each download, redirects included."""
    code = _code_only(SRC / "sources.py")
    loop = code.index("for _ in range ( max_redirects + 1 )")
    asked = code.index("reader . robots (", loop)
    checked = code.index("robots . allows ( url )", loop)
    fetched = code.index("reader . download (", loop)
    assert asked < checked < fetched


def test_the_buyers_sql_runs_only_after_the_lock() -> None:
    code = _code_only(SRC / "run.py")
    assert code.index("engine . lock ( )") < code.index("engine . query")


def test_the_lock_turns_off_external_access_and_freezes_settings() -> None:
    source = (SRC / "engine.py").read_text()
    assert "SET enable_external_access = false" in source
    assert "SET lock_configuration = true" in source
    assert (
        '"autoinstall_known_extensions": False' in source and '"autoload_known_extensions": False' in source
    )


async def test_the_client_refuses_cookies() -> None:
    """No cookies: the client is built with a jar that accepts none (this replaces a ban on cookies=)."""
    async with make_client() as client:
        client.cookies.extract_cookies(
            httpx.Response(
                200,
                headers={"set-cookie": "a=b; Path=/"},
                request=httpx.Request("GET", "https://a.test/"),
            )
        )
        assert not client.cookies
