"""The only code that sends requests. The access policy lives here:

* A file on a website is read only if that site's ``robots.txt`` lets any bot
  read it (RFC 9309, wildcards included): the rules for ``User-agent: *`` or
  our own name count. ``run.py`` asks before every download and every redirect.
* Apify's own API (the buyer's datasets and key-value store records) is an API
  published for programs; it is called as documented, with the run's own token,
  and the token is sent to that API's host and nowhere else.
* One plain GET per file, under an honest User-Agent that names us. No login,
  no proxies, no CAPTCHA solving, no headless browser, no rotating identities,
  and no cookies: the client refuses every cookie a site sets.
* A 401 or 403, or a bot challenge (``cf-mitigated: challenge``) whatever its
  status, is a refusal: reported as ``blocked`` and never retried.
* A 429 or 5xx is retried a small, fixed number of times with a capped wait.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from protego import Protego

from sql_query_files.models import Download, SourceStatus

ROBOT_NAME = "SqlQueryFiles"
USER_AGENT = f"{ROBOT_NAME}/0.1 (+https://apify.com; reads data files its robots.txt allows)"
MAX_RETRIES = 2
MAX_RETRY_AFTER_SECONDS = 30.0
CHUNK = 1 << 16

Sleep = Callable[[float], Awaitable[None]]


async def real_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _no_cookies() -> CookieJar:
    # Passed as a jar, httpx keeps it (a Cookies object would be copied into a default jar).
    return CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))


def make_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    # trust_env=False: an environment proxy would change who we appear to be.
    # follow_redirects=False: run.py follows them, asking robots.txt for each hop.
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT},
        timeout=httpx.Timeout(60.0),
        follow_redirects=False,
        trust_env=False,
        cookies=_no_cookies(),
        transport=transport,
    )


def is_challenge(response: httpx.Response) -> bool:
    """A bot challenge page (Cloudflare marks it ``cf-mitigated: challenge``). It is a refusal."""
    return response.headers.get("cf-mitigated", "").strip().lower() == "challenge"


def _wait(response: httpx.Response, attempt: int) -> float:
    try:
        wait = float(response.headers.get("retry-after", ""))
    except ValueError:
        wait = 2.0 * (attempt + 1)
    return max(0.0, min(wait, MAX_RETRY_AFTER_SECONDS))


@dataclass
class _Answer:
    response: httpx.Response | None
    reason: str = ""
    size: int = 0
    too_large: bool = False


async def _get(
    client: httpx.AsyncClient,
    url: str,
    dest: Path | None,
    max_bytes: int,
    sleep: Sleep,
    headers: dict[str, str] | None = None,
) -> _Answer:
    """GET ``url``; a 2xx body goes to ``dest`` (at most ``max_bytes``), any other is not kept."""
    reason = ""
    for attempt in range(MAX_RETRIES + 1):
        last = attempt == MAX_RETRIES
        try:
            async with client.stream("GET", url, headers=headers) as response:
                code = response.status_code
                if is_challenge(response):
                    return _Answer(response)  # a refusal: never retried, body not read
                if (code == 429 or code >= 500) and not last:
                    await sleep(_wait(response, attempt))
                    continue
                if dest is None:  # robots.txt: small, kept in memory
                    await response.aread()
                    return _Answer(response)
                if not 200 <= code < 300:
                    return _Answer(response)
                size = 0
                with dest.open("wb") as out:
                    async for chunk in response.aiter_bytes(CHUNK):
                        size += len(chunk)
                        if size > max_bytes:
                            return _Answer(response, size=size, too_large=True)
                        out.write(chunk)
                return _Answer(response, size=size)
        except httpx.HTTPError as exc:
            reason = (
                "could not connect: check the address"
                if isinstance(exc, httpx.ConnectError)
                else f"network error: {type(exc).__name__}"
            )
            if not last:
                await sleep(2.0 * (attempt + 1))
    return _Answer(None, reason)


class Robots:
    """One site's robots.txt rules for us. ``None`` rules means none were set (allow all)."""

    def __init__(self, rules: Protego | None) -> None:
        self._rules = rules

    def allows(self, url: str) -> bool:
        return self._rules is None or self._rules.can_fetch(url, ROBOT_NAME)


async def robots_for(client: httpx.AsyncClient, origin: str, sleep: Sleep) -> Robots | None:
    """The rules ``origin``'s robots.txt sets for us; None if it cannot be read.

    RFC 9309: a 4xx robots.txt means no rules; a 5xx, a challenge or no answer
    means nothing on the site should be read for now. A redirect is followed
    once, to the same site only.
    """
    answer = await _get(client, f"{origin}/robots.txt", None, 0, sleep)
    response = answer.response
    if response is not None and response.is_redirect:
        target = urlsplit(str(response.url.join(response.headers.get("location", ""))))
        if f"{target.scheme}://{target.netloc}" == origin:
            answer = await _get(client, target.geturl(), None, 0, sleep)
            response = answer.response
    if response is None or response.status_code >= 500 or is_challenge(response):
        return None
    if response.is_redirect or response.status_code >= 400:
        return Robots(None)
    return Robots(Protego.parse(response.text))


def _outcome(answer: _Answer, dest: Path, max_bytes: int) -> Download:
    response = answer.response
    if response is None:
        return Download(SourceStatus.UNREACHABLE, answer.reason)
    code = response.status_code
    final = str(response.url)
    if is_challenge(response):
        return Download(SourceStatus.BLOCKED, f"HTTP {code}: the site answered with a bot challenge")
    if code in (401, 403):
        return Download(SourceStatus.BLOCKED, f"HTTP {code}: the server refused access")
    if code in (404, 410):
        return Download(SourceStatus.NOT_FOUND, f"HTTP {code}: no such file")
    if code == 429:
        return Download(SourceStatus.RATE_LIMITED, "HTTP 429: the server asked us to slow down")
    if response.is_redirect:
        location = str(response.url.join(response.headers.get("location", "")))
        return Download(SourceStatus.LOADED, "redirect", final_url=location)
    if not 200 <= code < 300:
        return Download(SourceStatus.UNREACHABLE, f"HTTP {code}")
    if answer.too_large:
        dest.unlink(missing_ok=True)
        return Download(SourceStatus.TOO_LARGE, f"larger than {max_bytes // 1_000_000:,} MB")
    return Download(
        SourceStatus.LOADED,
        path=str(dest),
        size=answer.size,
        content_type=response.headers.get("content-type", "").split(";")[0].strip().lower(),
        final_url=final,
    )


async def download(client: httpx.AsyncClient, url: str, dest: Path, max_bytes: int, sleep: Sleep) -> Download:
    """One file from a website. A redirect is returned (``reason == "redirect"``), not followed."""
    return _outcome(await _get(client, url, dest, max_bytes, sleep), dest, max_bytes)


async def apify_download(
    client: httpx.AsyncClient,
    url: str,
    dest: Path,
    max_bytes: int,
    token: str,
    sleep: Sleep,
) -> Download:
    """One record or dataset from Apify's API, with the run's token (sent to that host only)."""
    headers = {"Authorization": f"Bearer {token}"} if token else None
    answer = await _get(client, url, dest, max_bytes, sleep, headers)
    result = _outcome(answer, dest, max_bytes)
    if result.reason == "redirect":
        # Apify serves large records from signed storage URLs; those carry their own
        # authorisation, so the token is not sent on.
        target = result.final_url
        return _outcome(await _get(client, target, dest, max_bytes, sleep), dest, max_bytes)
    return result
