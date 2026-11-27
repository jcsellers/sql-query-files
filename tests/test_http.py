"""The request layer: refusals are final, sizes are capped, the token goes only to Apify's API."""

from __future__ import annotations

from pathlib import Path

import httpx

from sql_query_files.http import apify_download, download, make_client, robots_for
from sql_query_files.models import SourceStatus


async def no_sleep(_: float) -> None:
    return None


def client(handler, log: list[httpx.Request] | None = None) -> httpx.AsyncClient:
    def wrapped(request: httpx.Request) -> httpx.Response:
        if log is not None:
            log.append(request)
        return handler(request)

    return make_client(httpx.MockTransport(wrapped))


async def test_a_file_is_saved_with_its_size_and_type(tmp_path: Path) -> None:
    async with client(
        lambda r: httpx.Response(200, content=b"a,b\n", headers={"content-type": "text/csv; charset=utf-8"})
    ) as c:
        got = await download(c, "https://a.test/x.csv", tmp_path / "x", 100, no_sleep)
    assert (got.status, got.size, got.content_type) == (SourceStatus.LOADED, 4, "text/csv")
    assert (tmp_path / "x").read_bytes() == b"a,b\n"


async def test_a_challenge_or_refusal_is_blocked_after_one_request(tmp_path: Path) -> None:
    for response in (
        httpx.Response(200, headers={"cf-mitigated": "challenge"}),
        httpx.Response(503, headers={"cf-mitigated": "challenge"}),
        httpx.Response(403),
        httpx.Response(401),
    ):
        log: list[httpx.Request] = []
        async with client(lambda r, resp=response: resp, log) as c:
            got = await download(c, "https://a.test/x.csv", tmp_path / "x", 100, no_sleep)
        assert got.status is SourceStatus.BLOCKED and len(log) == 1


async def test_other_answers(tmp_path: Path) -> None:
    cases = {
        404: SourceStatus.NOT_FOUND,
        429: SourceStatus.RATE_LIMITED,
        500: SourceStatus.UNREACHABLE,
        204: SourceStatus.LOADED,
    }
    for code, status in cases.items():
        log: list[httpx.Request] = []
        async with client(lambda r, code=code: httpx.Response(code), log) as c:
            got = await download(c, "https://a.test/x.csv", tmp_path / "x", 100, no_sleep)
        assert got.status is status, code
        assert len(log) == (3 if code in (429, 500) else 1), "429 and 5xx are retried twice"
    async with client(lambda r: httpx.Response(418)) as c:
        assert (await download(c, "https://a.test/x.csv", tmp_path / "x", 100, no_sleep)).reason == "HTTP 418"


async def test_a_file_over_the_cap_is_too_large_and_not_kept(tmp_path: Path) -> None:
    async with client(lambda r: httpx.Response(200, content=b"x" * 500_000)) as c:
        got = await download(c, "https://a.test/x.csv", tmp_path / "x", 1000, no_sleep)
    assert got.status is SourceStatus.TOO_LARGE and not (tmp_path / "x").exists()


async def test_a_redirect_is_returned_not_followed(tmp_path: Path) -> None:
    log: list[httpx.Request] = []
    async with client(lambda r: httpx.Response(302, headers={"location": "/elsewhere.csv"}), log) as c:
        got = await download(c, "https://a.test/x.csv", tmp_path / "x", 100, no_sleep)
    assert (got.reason, got.final_url, len(log)) == ("redirect", "https://a.test/elsewhere.csv", 1)


async def test_a_network_failure_is_unreachable(tmp_path: Path) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no", request=request)

    async with client(fail) as c:
        got = await download(c, "https://a.test/x.csv", tmp_path / "x", 100, no_sleep)
    assert got.status is SourceStatus.UNREACHABLE and "check the address" in got.reason

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    async with client(slow) as c:
        assert "ReadTimeout" in (await download(c, "https://a.test/x", tmp_path / "x", 100, no_sleep)).reason


async def test_robots_txt_rules() -> None:
    async with client(lambda r: httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")) as c:
        robots = await robots_for(c, "https://a.test", no_sleep)
    assert robots is not None and robots.allows("https://a.test/x.csv")
    assert not robots.allows("https://a.test/private/x.csv")
    async with client(lambda r: httpx.Response(404)) as c:
        missing = await robots_for(c, "https://a.test", no_sleep)
    assert missing is not None and missing.allows("https://a.test/private/x.csv"), (
        "a 4xx robots.txt sets no rules"
    )
    for answer in (httpx.Response(503), httpx.Response(200, headers={"cf-mitigated": "challenge"})):
        async with client(lambda r, a=answer: a) as c:
            assert await robots_for(c, "https://a.test", no_sleep) is None


async def test_robots_txt_redirects_are_followed_on_the_same_site_only() -> None:
    def same(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt" and request.url.scheme == "http":
            return httpx.Response(301, headers={"location": "http://a.test/robots-new.txt"})
        return httpx.Response(200, text="User-agent: *\nDisallow: /\n")

    async with client(same) as c:
        robots = await robots_for(c, "http://a.test", no_sleep)
    assert robots is not None and not robots.allows("http://a.test/x")

    async with client(
        lambda r: httpx.Response(301, headers={"location": "https://other.test/robots.txt"})
    ) as c:
        elsewhere = await robots_for(c, "https://a.test", no_sleep)
    assert elsewhere is not None and elsewhere.allows("https://a.test/x")


async def test_the_token_goes_to_the_api_and_not_to_where_it_redirects(tmp_path: Path) -> None:
    log: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.apify.com":
            return httpx.Response(302, headers={"location": "https://storage.test/signed?sig=1"})
        return httpx.Response(200, content=b"{}")

    async with client(handler, log) as c:
        got = await apify_download(c, "https://api.apify.com/v2/x", tmp_path / "x", 100, "tok", no_sleep)
    assert got.status is SourceStatus.LOADED
    assert log[0].headers["authorization"] == "Bearer tok"
    assert "authorization" not in log[1].headers

    async with client(lambda r: httpx.Response(200, content=b"{}"), log := []) as c:
        await apify_download(c, "https://api.apify.com/v2/x", tmp_path / "y", 100, "", no_sleep)
    assert "authorization" not in log[0].headers
