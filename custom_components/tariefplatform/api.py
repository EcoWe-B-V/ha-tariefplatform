"""Client for the Tariefplatform server."""

from __future__ import annotations

from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout
from yarl import URL

from .const import SCHEMA_VERSION


class ApiError(Exception):
    """The server cannot be reached or gave an unusable answer."""


class UnsupportedServer(ApiError):
    """The server speaks a version this integration does not know."""


def normalize_url(value: str) -> str:
    """Return the base address, or raise ValueError."""
    value = value.strip()
    url = URL(value if "://" in value else f"https://{value}")
    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError("invalid url")
    path = url.path.rstrip("/").removesuffix("/v1")
    return str(url.with_path(path).with_query(None).with_fragment(None)).rstrip("/")


class TariefplatformClient:
    """Reads the two addresses the integration needs."""

    def __init__(self, session: ClientSession, url: str) -> None:
        """Remember where the server is."""
        self._session = session
        self._url = url
        # The last answer per address, so an unchanged answer need not be sent again.
        self._last: dict[str, tuple[str, dict[str, Any]]] = {}

    async def _get(self, path: str) -> dict[str, Any]:
        last = self._last.get(path)
        try:
            async with self._session.get(
                f"{self._url}/v1/{path}",
                headers={"If-None-Match": last[0]} if last else None,
                timeout=ClientTimeout(total=20),
            ) as response:
                if last and response.status == 304:
                    return last[1]
                if response.status != 200:
                    raise ApiError(f"HTTP {response.status}")
                body = await response.json(content_type=None)
                etag = response.headers.get("ETag")
        except (TimeoutError, ClientError, ValueError) as err:
            raise ApiError(f"{type(err).__name__}: {err}") from err
        if not isinstance(body, dict):
            raise ApiError("unexpected answer")
        if etag:
            self._last[path] = (etag, body)
        return body

    async def snapshot(self) -> dict[str, Any]:
        """Prices for today and tomorrow, gas, taxes and the forecast."""
        body = await self._get("snapshot")
        if body.get("schema") != SCHEMA_VERSION:
            raise UnsupportedServer(f"schema {body.get('schema')}")
        if not {"electricity", "gas", "taxes", "forecast"} <= body.keys():
            raise ApiError("incomplete answer")
        return body

    async def suppliers(self) -> dict[str, dict[str, Any]]:
        """Tariffs of all suppliers, by id."""
        body = await self._get("suppliers")
        try:
            return {item["id"]: item for item in body["suppliers"]}
        except (KeyError, TypeError) as err:
            raise ApiError("unexpected answer") from err
