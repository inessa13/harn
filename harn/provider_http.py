"""Authenticated, single-attempt requests to a fixed provider API."""

import re
from enum import StrEnum
from urllib.parse import parse_qs, urlsplit

import httpx

from .config import Settings
from .git_urls import Host


class Failure(StrEnum):
    CREDENTIALS = "missing API credentials"
    DENIED = "access denied or repository unavailable"
    THROTTLED = "rate limit exceeded"
    CONFLICT = "validation or duplicate conflict"
    TRANSPORT = "API unavailable"
    MALFORMED = "invalid API response"
    AMBIGUOUS = "multiple matching pull requests"
    UNCERTAIN = "unknown creation outcome"


class ProviderError(Exception):
    def __init__(self, host: Host, operation: str, kind: Failure,
                 status: int | None = None, retry_after: int | None = None):
        self.host = host
        self.operation = operation
        self.kind = kind
        self.status = status
        self.retry_after = retry_after
        suffix = f" (HTTP {status})" if status else ""
        super().__init__(f"{host} {operation}: {kind}{suffix}.")


def api_client(host: Host, operation: str, settings: Settings | None,
               transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    if settings is not None:
        if host == Host.GITHUB:
            token = settings.github_token.get_secret_value().strip()
            if token and token.isascii() and token.isprintable():
                return httpx.AsyncClient(
                    base_url="https://api.github.com", transport=transport, trust_env=False,
                    timeout=httpx.Timeout(30, connect=5), follow_redirects=False,
                    headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"},
                )
        elif host == Host.BITBUCKET:
            email = settings.bitbucket_email.get_secret_value().strip()
            token = settings.bitbucket_api_token.get_secret_value().strip()
            if email and token and ":" not in email:
                return httpx.AsyncClient(
                    base_url="https://api.bitbucket.org", transport=transport, trust_env=False,
                    timeout=httpx.Timeout(30, connect=5), follow_redirects=False,
                    auth=httpx.BasicAuth(email, token),
                )
    raise ProviderError(host, operation, Failure.CREDENTIALS)


async def request(client: httpx.AsyncClient, host: Host, operation: str,
                  path: str, *, params=None, payload=None) -> httpx.Response:
    """Never retry a write. A successful POST can outlive its response."""
    if not re.fullmatch(r"/[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*", path) or set(path.split("/")) & {".", ".."}:
        raise ProviderError(host, operation, Failure.MALFORMED)
    write = payload is not None
    uncertain = Failure.UNCERTAIN if write else Failure.TRANSPORT
    try:
        response = await client.request("POST" if write else "GET", path, params=params, json=payload)
    except (httpx.HTTPError, httpx.InvalidURL, OSError):
        raise ProviderError(host, operation, uncertain) from None
    status = response.status_code
    if status == (201 if write else 200):
        return response
    delay = response.headers.get("retry-after", "")
    seconds = int(delay) if re.fullmatch(r"[0-9]{1,9}", delay) else None
    if status == 429 or (status == 403 and (delay or response.headers.get("x-ratelimit-remaining") == "0")):
        kind = Failure.THROTTLED
    elif status in {401, 403, 404}:
        kind = Failure.DENIED
    elif status in {400, 409, 422}:
        kind = Failure.CONFLICT
    elif write or status >= 500 or status == 408:
        kind = uncertain
    else:
        kind = Failure.MALFORMED
    raise ProviderError(host, operation, kind, status, seconds)


def next_page(response: httpx.Response, link: str) -> int:
    """Only accept a forward page on this collection. Rebuild all filters locally."""
    if not isinstance(link, str) or not link.isprintable():
        raise ValueError
    url = urlsplit(link)
    current = response.request.url
    if (url.scheme != "https" or url.netloc != current.host
            or url.path != current.path or url.fragment):
        raise ValueError
    params = parse_qs(url.query, keep_blank_values=True, strict_parsing=True)
    page, = params.pop("page")
    if not re.fullmatch("[1-9][0-9]{0,8}", page) or int(page) != int(current.params.get("page", "1")) + 1:
        raise ValueError
    if any(sorted(values) != sorted(current.params.get_list(k)) for k, values in params.items()):
        raise ValueError
    return int(page)
