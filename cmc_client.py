"""Thin client for the CoinMarketCap Pro API.

Standard library only (urllib / json / hashlib / os).

Design notes
------------
* The API key is read from the ``CMC_API_KEY`` environment variable, or from a
  ``.env`` file in the repository root (parsed manually, no dependencies).
  When no key is present, the client falls back to the registered Muse
  connector ``custom.coinmarketcap``: each call shells out to the connector
  helper ``cmc.py``, which carries a credential surrogate that the runtime
  swaps for the real key on requests to pro-api.coinmarketcap.com. The key
  itself never appears in this process.
* Every live response is cached under ``cache/`` keyed by a hash of
  endpoint + parameters, so re-running the agent costs zero additional API
  credits (Basic-plan credits are precious).
* The OHLCV historical endpoint can be plan-gated. On the Basic tier it may
  answer HTTP 400/403; the client raises :class:`CMCPlanGatedError` for that
  endpoint only, so callers can degrade gracefully instead of crashing.
* ``offline=True`` swaps the network for canned responses in ``samples/``
  (CMC-shaped JSON), so the full pipeline runs with no key and no network.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://pro-api.coinmarketcap.com"

GLOBAL_METRICS_PATH = "/v1/global-metrics/quotes/latest"
LISTINGS_PATH = "/v1/cryptocurrency/listings/latest"
QUOTES_PATH = "/v1/cryptocurrency/quotes/latest"
OHLCV_PATH = "/v2/cryptocurrency/ohlcv/historical"

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

# Helper of the registered `custom.coinmarketcap` connector, used as the
# live transport when no CMC_API_KEY is available locally.
CONNECTOR_HELPER = os.path.normpath(
    os.path.join(
        REPO_ROOT,
        "..",
        "custom-connectors",
        "custom.coinmarketcap",
        "bin",
        "cmc.py",
    )
)


class CMCError(Exception):
    """Any unrecoverable client problem (missing key, HTTP error, bad JSON)."""


class CMCPlanGatedError(CMCError):
    """The endpoint exists but the current plan does not include it."""


def _load_dotenv(path: str) -> dict:
    """Parse a minimal KEY=VALUE .env file. Returns {} if it does not exist."""
    values = {}
    if not os.path.exists(path):
        return values
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def resolve_api_key() -> str | None:
    """Env var wins; fall back to CMC_API_KEY in the repo-root .env file."""
    key = os.environ.get("CMC_API_KEY")
    if key:
        return key.strip()
    return _load_dotenv(os.path.join(REPO_ROOT, ".env")).get("CMC_API_KEY")


class CMCClient:
    def __init__(
        self,
        api_key: str | None = None,
        offline: bool = False,
        samples_dir: str | None = None,
        cache_dir: str | None = None,
        timeout: int = 30,
    ):
        self.offline = offline
        self.samples_dir = samples_dir or os.path.join(REPO_ROOT, "samples")
        self.cache_dir = cache_dir or os.path.join(REPO_ROOT, "cache")
        self.timeout = timeout
        self.api_key = api_key if api_key is not None else resolve_api_key()
        if self.offline:
            self.transport = "offline"
        elif self.api_key:
            self.transport = "direct"
        else:
            # No local key: use the registered connector's helper, which
            # authenticates with a surrogate credential.
            self.transport = "connector"
            if not os.path.exists(CONNECTOR_HELPER):
                raise CMCError(
                    "No CMC API key found and the custom.coinmarketcap "
                    f"connector helper is missing at {CONNECTOR_HELPER}. "
                    "Set CMC_API_KEY, create a .env file (see .env.example), "
                    "connect the connector, or run with --offline."
                )

    # ------------------------------------------------------------------ #
    # Transport
    # ------------------------------------------------------------------ #
    def _cache_path(self, path: str, params: dict) -> str:
        raw = path + "?" + urllib.parse.urlencode(sorted(params.items()))
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
        return os.path.join(self.cache_dir, digest + ".json")

    def _get(self, path: str, params: dict) -> dict:
        if self.offline:
            return self._get_offline(path, params)

        cache_file = self._cache_path(path, params)
        if os.path.exists(cache_file):
            with open(cache_file, "r", encoding="utf-8") as fh:
                return json.load(fh)

        if self.transport == "connector":
            payload = self._fetch_connector(path, params)
        else:
            payload = self._fetch_direct(path, params)

        status = payload.get("status", {})
        if status.get("error_code") not in (0, None):
            raise CMCError(
                f"CMC API error {status.get('error_code')} for {path}: "
                f"{status.get('error_message')}"
            )

        os.makedirs(self.cache_dir, exist_ok=True)
        with open(cache_file, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        return payload

    def _fetch_direct(self, path: str, params: dict) -> dict:
        """Direct HTTPS call with the locally held API key."""
        url = BASE_URL + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            headers={
                "Accepts": "application/json",
                "X-CMC_PRO_API_KEY": self.api_key,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            if path == OHLCV_PATH and exc.code in (400, 403):
                raise CMCPlanGatedError(
                    f"OHLCV historical is not available on this plan "
                    f"(HTTP {exc.code}). The agent will fall back to "
                    f"quote-window volatility. Detail: {body}"
                ) from exc
            raise CMCError(f"CMC API HTTP {exc.code} for {path}: {body}") from exc
        except urllib.error.URLError as exc:
            raise CMCError(f"Network error calling {path}: {exc.reason}") from exc

    def _fetch_connector(self, path: str, params: dict) -> dict:
        """Live call through the custom.coinmarketcap connector helper.

        The helper prints the raw JSON response on stdout; on an HTTP error
        it prints the status and the CMC error body on stderr and exits 1.
        """
        if path == GLOBAL_METRICS_PATH:
            argv = ["global"]
        elif path == LISTINGS_PATH:
            argv = ["listings", "--limit", str(params.get("limit", 100))]
        elif path == QUOTES_PATH:
            argv = ["quotes", "--symbol", str(params.get("symbol", ""))]
        elif path == OHLCV_PATH:
            argv = [
                "ohlcv",
                "--symbol",
                str(params.get("symbol", "")),
                "--count",
                str(params.get("count", 90)),
            ]
        else:  # pragma: no cover - defensive
            raise CMCError(f"No connector command mapped for endpoint {path}")
        try:
            proc = subprocess.run(
                [sys.executable, CONNECTOR_HELPER] + argv,
                capture_output=True,
                text=True,
                timeout=self.timeout + 60,
            )
        except subprocess.TimeoutExpired as exc:
            raise CMCError(
                f"Connector helper timed out calling {path}."
            ) from exc
        if proc.returncode != 0:
            detail = proc.stderr.strip()[:300]
            match = re.search(r"HTTP (\d+)", detail)
            code = int(match.group(1)) if match else None
            if path == OHLCV_PATH and code in (400, 403):
                raise CMCPlanGatedError(
                    f"OHLCV historical is not available on this plan "
                    f"(HTTP {code}). The agent will fall back to "
                    f"quote-window volatility. Detail: {detail}"
                )
            raise CMCError(
                f"CMC API call via connector failed for {path}: {detail}"
            )
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise CMCError(
                f"Connector helper returned non-JSON output for {path}."
            ) from exc

    def _get_offline(self, path: str, params: dict) -> dict:
        """Serve canned CMC-shaped responses from samples/."""
        if path == GLOBAL_METRICS_PATH:
            name = "global_metrics.json"
        elif path == LISTINGS_PATH:
            name = "listings.json"
        elif path == QUOTES_PATH:
            name = "quotes.json"
        elif path == OHLCV_PATH:
            symbol = str(params.get("symbol", "")).upper()
            name = f"ohlcv_{symbol}.json"
            full = os.path.join(self.samples_dir, name)
            if not os.path.exists(full):
                # Mirror the live plan-gated behaviour so the fallback path
                # is exercised in offline runs too.
                raise CMCPlanGatedError(
                    f"No sample OHLCV file for {symbol}; treating as unavailable."
                )
        else:  # pragma: no cover - defensive
            raise CMCError(f"Unknown endpoint {path}")
        full = os.path.join(self.samples_dir, name)
        if not os.path.exists(full):
            raise CMCError(f"Missing sample file: {full}")
        with open(full, "r", encoding="utf-8") as fh:
            return json.load(fh)

    # ------------------------------------------------------------------ #
    # Endpoints
    # ------------------------------------------------------------------ #
    def global_metrics(self) -> dict:
        """GET /v1/global-metrics/quotes/latest -> the `data` object."""
        payload = self._get(GLOBAL_METRICS_PATH, {"convert": "USD"})
        return payload["data"]

    def listings(self, limit: int = 100) -> list:
        """GET /v1/cryptocurrency/listings/latest -> list of asset dicts."""
        limit = max(1, min(int(limit), 100))
        payload = self._get(
            LISTINGS_PATH,
            {
                "start": 1,
                "limit": limit,
                "convert": "USD",
                "sort": "market_cap",
                "sort_dir": "desc",
                "cryptocurrency_type": "coins",
            },
        )
        return payload["data"]

    def quotes(self, symbols: list[str]) -> dict:
        """GET /v1/cryptocurrency/quotes/latest -> {SYMBOL: asset dict}."""
        payload = self._get(
            QUOTES_PATH,
            {"symbol": ",".join(s.upper() for s in symbols), "convert": "USD"},
        )
        data = payload["data"]
        # The API returns a list per symbol in newer responses; normalise.
        out = {}
        for sym, value in data.items():
            out[sym] = value[0] if isinstance(value, list) else value
        return out

    def ohlcv_daily(self, symbol: str, count: int = 90) -> list | None:
        """GET /v2/cryptocurrency/ohlcv/historical (daily).

        Returns a list of quote dicts (oldest first), or None when the
        endpoint is plan-gated / unavailable. Never raises for plan issues.
        """
        try:
            payload = self._get(
                OHLCV_PATH,
                {
                    "symbol": symbol.upper(),
                    "convert": "USD",
                    "interval": "daily",
                    "count": count,
                },
            )
        except CMCPlanGatedError:
            return None
        data = payload.get("data", {})
        quotes = data.get("quotes", []) if isinstance(data, dict) else []
        return quotes or None
