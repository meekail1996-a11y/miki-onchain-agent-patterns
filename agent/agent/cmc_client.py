"""Read-only CoinMarketCap v3 client for optional, informational market context.

This module only performs GET requests. Its output is display-only context and
must never be used by PolicyEngine, an allowlist, a daily cap, or an execution
decision. The only endpoint exposed here is CoinMarketCap v3 quotes/latest.

Configuration:
    CMC_API_KEY environment variable, or the api_key constructor argument.

Production requests are restricted to the official HTTPS origin. Redirects are
refused so the API key cannot be forwarded to another host. Response bodies are
limited to 1 MiB.
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.parse
from contextlib import closing
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_KEY_ENV = "CMC_API_KEY"
OFFICIAL_HOST = "pro-api.coinmarketcap.com"
DEFAULT_BASE_URL = f"https://{OFFICIAL_HOST}"
QUOTES_PATH = "/v3/cryptocurrency/quotes/latest"
DEFAULT_TIMEOUT = 10.0
MAX_IDS = 100
MAX_PRICE_USD = 1e15
MAX_RESPONSE_BYTES = 1024 * 1024
READ_CHUNK_BYTES = 64 * 1024
ID_PATTERN = re.compile(r"^[0-9]+$")


class CmcError(Exception):
    """Base class for failures reported by this client."""


class CmcConfigError(CmcError):
    """The client is not configured or a request argument is invalid."""


class CmcTransportError(CmcError):
    """The request did not produce a usable response."""


class CmcRateLimitError(CmcError):
    """CoinMarketCap returned HTTP 429."""


class CmcResponseError(CmcError):
    """The response could not be trusted as quote data."""


@dataclass(frozen=True)
class Quote:
    """One asset's USD quote; informational only."""

    id: int
    symbol: str
    price_usd: float
    percent_change_24h: float | None = None
    last_updated: str | None = None


class _NoRedirectHandler(HTTPRedirectHandler):
    """Refuse redirects instead of forwarding the API key to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _build_opener():
    """Build an opener whose redirect handler refuses every redirect."""
    return build_opener(_NoRedirectHandler())


def urlopen(request, timeout=None):
    """Production request entry point with redirect following disabled."""
    opener = _build_opener()
    if timeout is None:
        return opener.open(request)
    return opener.open(request, timeout=timeout)


def _is_redirect(status: Any) -> bool:
    return isinstance(status, int) and not isinstance(status, bool) and 300 <= status < 400


def _redirect_message(status: int) -> str:
    return (
        f"CoinMarketCap returned HTTP {status} redirect; redirects are refused "
        "so the API key is never forwarded to another origin"
    )


def _validate_base_url(base_url: Any, *, allow_test_origin: bool) -> str:
    """Validate an origin; tests may inject a non-production HTTPS origin."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise CmcConfigError("base_url must be a non-empty string")
    if any(ch.isspace() or ord(ch) < 0x20 for ch in base_url):
        raise CmcConfigError("base_url must not contain whitespace or control characters")

    try:
        parts = urllib.parse.urlsplit(base_url)
    except ValueError as exc:
        raise CmcConfigError("base_url is not a valid URL") from exc

    if parts.scheme != "https":
        raise CmcConfigError("base_url must use https")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise CmcConfigError("base_url must not contain credentials")
    if parts.query:
        raise CmcConfigError("base_url must not contain a query string")
    if parts.fragment:
        raise CmcConfigError("base_url must not contain a fragment")
    if parts.path not in ("", "/"):
        raise CmcConfigError("base_url must not contain a path")

    try:
        port = parts.port
    except ValueError as exc:
        raise CmcConfigError("base_url has an invalid port") from exc

    host = (parts.hostname or "").strip()
    if not host:
        raise CmcConfigError("base_url must include a hostname")
    if not allow_test_origin:
        if host != OFFICIAL_HOST:
            raise CmcConfigError(f"base_url must be {DEFAULT_BASE_URL}")
        if port is not None:
            raise CmcConfigError(f"base_url must be {DEFAULT_BASE_URL} without a port")

    return f"https://{host}:{port}" if port is not None else f"https://{host}"


def normalise_ids(ids: int | str | Iterable[int | str]) -> list[int]:
    """Validate positive CMC numeric IDs, de-duplicate and preserve order."""
    if isinstance(ids, (int, str)) and not isinstance(ids, bool):
        raw_values: list[Any] = [ids]
    else:
        try:
            raw_values = list(ids)
        except (TypeError, ValueError) as exc:
            raise CmcConfigError("ids must be an integer, numeric string, or iterable of IDs") from exc

    cleaned: list[int] = []
    for raw in raw_values:
        if isinstance(raw, bool):
            raise CmcConfigError("each ID must be a positive integer")
        if isinstance(raw, int):
            value = raw
        elif isinstance(raw, str) and ID_PATTERN.fullmatch(raw.strip()):
            value = int(raw.strip())
        else:
            raise CmcConfigError(f"invalid CoinMarketCap ID: {raw!r}")
        if value <= 0:
            raise CmcConfigError(f"invalid CoinMarketCap ID: {raw!r}")
        if value not in cleaned:
            cleaned.append(value)

    if not cleaned:
        raise CmcConfigError("at least one ID is required")
    if len(cleaned) > MAX_IDS:
        raise CmcConfigError(f"at most {MAX_IDS} IDs can be requested at once")
    return cleaned


def _checked_price(value: Any, asset_id: int) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CmcResponseError(f"CoinMarketCap returned an invalid price for ID {asset_id}")
    price = float(value)
    if not math.isfinite(price) or price <= 0 or price > MAX_PRICE_USD:
        raise CmcResponseError(f"CoinMarketCap returned an invalid price for ID {asset_id}")
    return price


def _checked_change(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    change = float(value)
    return change if math.isfinite(change) else None


def _check_status(payload: dict[str, Any]) -> None:
    status = payload.get("status")
    if isinstance(status, dict):
        error_code = status.get("error_code", 0)
        if error_code not in (0, "0", None, False):
            message = str(status.get("error_message") or "").strip()
            detail = f": {message}" if message else ""
            raise CmcResponseError(f"CoinMarketCap API error {error_code}{detail}")


def parse_quotes(payload: dict[str, Any], ids: int | str | Iterable[int | str]) -> dict[int, Quote]:
    """Parse v3's data array and select the USD quote for every requested ID."""
    wanted = normalise_ids(ids)
    data = payload.get("data")
    if not isinstance(data, list):
        raise CmcResponseError("CoinMarketCap response is missing quote data")

    by_id: dict[int, dict[str, Any]] = {}
    for entry in data:
        if not isinstance(entry, dict):
            raise CmcResponseError("CoinMarketCap response contains an invalid asset entry")
        raw_id = entry.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
            raise CmcResponseError("CoinMarketCap response contains an invalid asset ID")
        if raw_id in by_id:
            raise CmcResponseError(f"CoinMarketCap response contains duplicate asset ID {raw_id}")
        by_id[raw_id] = entry

    quotes: dict[int, Quote] = {}
    for asset_id in wanted:
        entry = by_id.get(asset_id)
        if not isinstance(entry, dict):
            raise CmcResponseError(f"CoinMarketCap response is missing a quote for ID {asset_id}")

        symbol = entry.get("symbol")
        if not isinstance(symbol, str) or not symbol.strip():
            raise CmcResponseError(f"CoinMarketCap response is missing a symbol for ID {asset_id}")

        quote_blocks = entry.get("quote")
        if not isinstance(quote_blocks, list):
            raise CmcResponseError(f"CoinMarketCap response is missing a quote for ID {asset_id}")
        usd = next(
            (item for item in quote_blocks
             if isinstance(item, dict) and item.get("symbol") == "USD"),
            None,
        )
        if not isinstance(usd, dict):
            raise CmcResponseError(f"CoinMarketCap response is missing a USD quote for ID {asset_id}")
        if "price" not in usd:
            raise CmcResponseError(f"CoinMarketCap response is missing a price for ID {asset_id}")

        updated = usd.get("last_updated") or entry.get("last_updated")
        quotes[asset_id] = Quote(
            id=asset_id,
            symbol=symbol.strip().upper(),
            price_usd=_checked_price(usd["price"], asset_id),
            percent_change_24h=_checked_change(usd.get("percent_change_24h")),
            last_updated=updated if isinstance(updated, str) else None,
        )
    return quotes


def _read_limited(response: Any) -> bytes:
    """Read at most MAX_RESPONSE_BYTES + 1 bytes to detect oversized bodies."""
    chunks: list[bytes] = []
    total = 0
    while total <= MAX_RESPONSE_BYTES:
        chunk = response.read(min(READ_CHUNK_BYTES, MAX_RESPONSE_BYTES + 1 - total))
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        elif not isinstance(chunk, (bytes, bytearray)):
            raise CmcResponseError("CoinMarketCap response was not a byte stream")
        data = bytes(chunk)
        chunks.append(data)
        total += len(data)

    body = b"".join(chunks)
    if len(body) > MAX_RESPONSE_BYTES:
        raise CmcResponseError(
            f"CoinMarketCap response exceeded the {MAX_RESPONSE_BYTES}-byte limit"
        )
    return body


def parse_api_response(body: str, ids: int | str | Iterable[int | str]) -> dict[int, Quote]:
    """Decode and parse a CoinMarketCap v3 response."""
    try:
        payload = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise CmcResponseError("CoinMarketCap response was not valid JSON") from exc
    if not isinstance(payload, dict):
        raise CmcResponseError("CoinMarketCap response was not a JSON object")
    _check_status(payload)
    return parse_quotes(payload, ids)


class CmcClient:
    """Read-only CoinMarketCap v3 quotes client."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        opener: Any = None,
    ) -> None:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise CmcConfigError("timeout must be a positive number of seconds")
        self._api_key = api_key if api_key is not None else os.getenv(API_KEY_ENV, "")
        self.base_url = _validate_base_url(base_url, allow_test_origin=opener is not None)
        self.timeout = float(timeout)
        self._opener = opener

    def _require_key(self) -> str:
        api_key = (self._api_key or "").strip()
        if not api_key:
            raise CmcConfigError(
                f"{API_KEY_ENV} is not set; CoinMarketCap context is optional and disabled"
            )
        return api_key

    def _request(self, ids: list[int]) -> str:
        api_key = self._require_key()
        query = urllib.parse.urlencode({"id": ",".join(str(item) for item in ids), "convert": "USD"})
        request = Request(
            f"{self.base_url}{QUOTES_PATH}?{query}",
            headers={"X-CMC_PRO_API_KEY": api_key, "Accept": "application/json"},
            method="GET",
        )
        opener = self._opener or urlopen

        try:
            response = opener(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            if _is_redirect(exc.code):
                raise CmcResponseError(_redirect_message(exc.code)) from exc
            if exc.code == 429:
                raise CmcRateLimitError("CoinMarketCap rate limit reached (HTTP 429)") from exc
            raise CmcResponseError(f"CoinMarketCap returned HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise CmcTransportError(
                    f"CoinMarketCap request timed out after {self.timeout:g}s"
                ) from exc
            raise CmcTransportError("CoinMarketCap request failed: connection error") from exc
        except TimeoutError as exc:
            raise CmcTransportError(
                f"CoinMarketCap request timed out after {self.timeout:g}s"
            ) from exc
        except OSError as exc:
            raise CmcTransportError("CoinMarketCap request failed: connection error") from exc

        try:
            with closing(response):
                status = getattr(response, "status", None)
                if _is_redirect(status):
                    raise CmcResponseError(_redirect_message(status))
                if status == 429:
                    raise CmcRateLimitError("CoinMarketCap rate limit reached (HTTP 429)")
                if isinstance(status, int) and status >= 400:
                    raise CmcResponseError(f"CoinMarketCap returned HTTP {status}")
                raw = _read_limited(response)
        except CmcError:
            raise
        except TimeoutError as exc:
            raise CmcTransportError(
                f"CoinMarketCap response timed out after {self.timeout:g}s"
            ) from exc
        except OSError as exc:
            raise CmcTransportError("CoinMarketCap response failed: connection error") from exc

        return raw.decode("utf-8", "replace")

    def get_quotes(self, ids: int | str | Iterable[int | str]) -> dict[int, Quote]:
        """Fetch USD quotes for numeric CoinMarketCap IDs."""
        wanted = normalise_ids(ids)
        return parse_api_response(self._request(wanted), wanted)
