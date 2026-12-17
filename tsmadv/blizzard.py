"""Minimal Blizzard Game Data API client (standard library only).

Credentials come only from the environment (BLIZZARD_CLIENT_ID and
BLIZZARD_CLIENT_SECRET) and are never logged, printed or written to disk.
The access token lives in memory for the life of the process.

Blizzard's terms (develop.battle.net): stay under 100 requests/second and
36,000/hour, and refresh or delete cached API data within 30 days. This client
defaults to 5 requests/second; items.py enforces the 30-day refresh.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

TOKEN_URL = "https://oauth.battle.net/token"
API_HOST = "https://{region}.api.blizzard.com"
# static-forever-us answered for WoW Forever items in the probe of 2026-12-17; the others are
# fallbacks. The first one that knows an item is remembered. Override with BLIZZARD_NAMESPACES.
DEFAULT_NAMESPACES = ["static-forever-{region}", "static-classic1x-{region}", "static-classic-{region}"]
USER_AGENT = "tsm-advisor/0.1 (personal market tool)"


class BlizzardError(RuntimeError):
    pass


class MissingCredentials(BlizzardError):
    pass


# transport(method, url, headers, body) -> (status, bytes)
Transport = Callable[[str, str, dict, bytes | None], tuple[int, bytes]]


def urllib_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers={"User-Agent": USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() or b""


class RateLimiter:
    def __init__(self, per_second: float = 5.0, per_hour: int = 30000, clock=time.monotonic, sleep=time.sleep):
        self.interval = 1.0 / per_second
        self.per_hour = per_hour
        self.clock, self.sleep = clock, sleep
        self.last = None
        self.window_start = None
        self.count = 0

    def wait(self) -> None:
        now = self.clock()
        if self.window_start is None or now - self.window_start >= 3600:
            self.window_start, self.count = now, 0
        if self.count >= self.per_hour:
            raise BlizzardError("hourly request budget used up; try again later")
        if self.last is not None and now - self.last < self.interval:
            self.sleep(self.interval - (now - self.last))
        self.last = self.clock()
        self.count += 1


class BlizzardClient:
    def __init__(self, client_id: str, client_secret: str, region: str = "us", locale: str = "en_US",
                 namespaces: list[str] | None = None, transport: Transport = urllib_transport,
                 limiter: RateLimiter | None = None):
        if not client_id or not client_secret:
            raise MissingCredentials("Blizzard client ID and secret are not set")
        self._id, self._secret = client_id, client_secret
        self.region, self.locale = region, locale
        self.namespaces = [n.format(region=region) for n in (namespaces or DEFAULT_NAMESPACES)]
        self.transport = transport
        self.limiter = limiter or RateLimiter()
        self._token: str | None = None
        self._token_expires = 0.0
        self.namespace_used: str | None = None

    def __repr__(self) -> str:  # never show credentials
        return f"BlizzardClient(region={self.region!r}, namespaces={self.namespaces!r})"

    @classmethod
    def from_env(cls, **kwargs) -> "BlizzardClient":
        cid = os.environ.get("BLIZZARD_CLIENT_ID", "").strip()
        secret = os.environ.get("BLIZZARD_CLIENT_SECRET", "").strip()
        if not cid or not secret:
            raise MissingCredentials(
                "Set BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET as environment variables "
                "(Windows: setx in PowerShell, then open a new window).")
        region = os.environ.get("BLIZZARD_REGION", kwargs.pop("region", "us"))
        ns_env = os.environ.get("BLIZZARD_NAMESPACES")
        namespaces = [n.strip() for n in ns_env.split(",") if n.strip()] if ns_env else kwargs.pop("namespaces", None)
        return cls(cid, secret, region=region, namespaces=namespaces, **kwargs)

    # ------------------------------------------------------------ auth
    def _get_token(self) -> str:
        if self._token and time.time() < self._token_expires - 60:
            return self._token
        basic = base64.b64encode(f"{self._id}:{self._secret}".encode()).decode()
        self.limiter.wait()
        status, body = self.transport(
            "POST", TOKEN_URL,
            {"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
            b"grant_type=client_credentials",
        )
        if status != 200:
            raise BlizzardError(f"token request failed with HTTP {status} (check the client ID and secret)")
        data = json.loads(body)
        self._token = data["access_token"]
        self._token_expires = time.time() + int(data.get("expires_in", 3600))
        return self._token

    # ------------------------------------------------------------ requests
    def get(self, path: str, namespace: str, **params) -> tuple[int, dict | None]:
        query = urllib.parse.urlencode({"namespace": namespace, "locale": self.locale, **params})
        url = f"{API_HOST.format(region=self.region)}{path}?{query}"
        for attempt in range(3):
            self.limiter.wait()
            status, body = self.transport("GET", url, {"Authorization": f"Bearer {self._get_token()}"}, None)
            if status == 401 and attempt == 0:
                self._token = None  # expired token: fetch a new one once
                continue
            if status == 429:
                time.sleep(2 ** attempt)
                continue
            if status == 200:
                return status, json.loads(body)
            return status, None
        return status, None

    def item(self, item_id: int) -> dict | None:
        """Item data from the first namespace that knows it, or None if none does."""
        order = ([self.namespace_used] if self.namespace_used else []) + \
                [n for n in self.namespaces if n != self.namespace_used]
        for ns in order:
            status, data = self.get(f"/data/wow/item/{int(item_id)}", ns)
            if status == 200 and data:
                self.namespace_used = ns
                data["_namespace"] = ns
                return data
            if status not in (404, 400):
                raise BlizzardError(f"item {item_id}: HTTP {status} from namespace {ns}")
        return None
