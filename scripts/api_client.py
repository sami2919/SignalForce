"""Base HTTP API client with retry logic, rate-limit handling, and backoff.

Provides:
- APIError / RateLimitError exception hierarchy
- BaseAPIClient: generic session-based HTTP client that scanners inherit from
"""

from __future__ import annotations

import logging
import time
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import requests

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Exception types
# ---------------------------------------------------------------------------


class APIError(Exception):
    """Raised when an API request fails with a non-retryable error."""

    def __init__(self, *, status_code: int, message: str, url: str) -> None:
        super().__init__(f"HTTP {status_code} — {message} [{url}]")
        self.status_code = status_code
        self.message = message
        self.url = url


class RateLimitError(APIError):
    """Raised when all retry attempts have been exhausted due to rate limiting."""

    def __init__(
        self, *, status_code: int, message: str, url: str, retry_after: int | None
    ) -> None:
        super().__init__(status_code=status_code, message=message, url=url)
        self.retry_after = retry_after


# ---------------------------------------------------------------------------
# Base client
# ---------------------------------------------------------------------------

_SERVER_ERROR_CODES = {500, 502, 503}
_CLIENT_ERROR_NO_RETRY = {400, 401, 404}
_MAX_RETRIES = 3
_BACKOFF_BASE = 1  # seconds

# Maximum number of seconds we will sleep on a server-supplied Retry-After or
# X-RateLimit-Reset header.  Without a cap a hostile/compromised endpoint can
# instruct the client to sleep for days (e.g. Retry-After: 86400).
_MAX_RETRY_SLEEP = 300  # 5 minutes
# Rate-limit retries (429, or 403 with an exhausted quota) are bounded too: a limit that never
# clears raises RateLimitError instead of retrying forever.
_MAX_RATE_LIMIT_RETRIES = 5

# Query-string parameter names that carry credentials and must be scrubbed from
# URLs before they appear in log messages or exception strings.
_SENSITIVE_PARAMS = frozenset({"api_key", "apikey", "key", "token", "secret", "access_token"})


def _scrub_url(url: str) -> str:
    """Return url with credential query-string parameters replaced by <redacted>.

    Only parameters whose names are in _SENSITIVE_PARAMS are affected.
    The path, host, and non-sensitive query params are preserved unchanged.
    """
    parts = urlsplit(url)
    if not parts.query:
        return url
    qs = parse_qs(parts.query, keep_blank_values=True)
    redacted = {k: ["<redacted>"] if k.lower() in _SENSITIVE_PARAMS else v for k, v in qs.items()}
    new_query = urlencode(redacted, doseq=True)
    return urlunsplit(parts._replace(query=new_query))


class BaseAPIClient:
    """Generic HTTP client with exponential backoff and rate-limit handling."""

    def __init__(
        self,
        base_url: str,
        auth_headers: dict | None = None,
        timeout: int = 30,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._session = requests.Session()
        if auth_headers:
            self._session.headers.update(auth_headers)

    # ------------------------------------------------------------------
    # Public convenience methods
    # ------------------------------------------------------------------

    def get(self, endpoint: str, params: dict | None = None) -> dict:
        """Perform a GET request and return the parsed JSON response."""
        return self._request("GET", endpoint, params=params)

    def get_list(self, endpoint: str, params: dict | None = None) -> list[dict]:
        """GET an endpoint that returns a JSON array (e.g. Socrata) and return it."""
        return self._request("GET", endpoint, params=params)  # type: ignore[return-value]

    def post(self, endpoint: str, json_data: dict | None = None) -> dict:
        """Perform a POST request and return the parsed JSON response."""
        return self._request("POST", endpoint, json_data=json_data)

    # ------------------------------------------------------------------
    # Core request method
    # ------------------------------------------------------------------

    def _request(
        self,
        method: str,
        endpoint: str,
        params: dict | None = None,
        json_data: dict | None = None,
    ) -> dict:
        """Make an HTTP request with retry / backoff logic.

        Retry strategy:
        - 429: sleep Retry-After (or 1s default), retry (not counted as backoff retry);
          at most _MAX_RATE_LIMIT_RETRIES times, then RateLimitError
        - 403 + X-RateLimit-Remaining=0: sleep until X-RateLimit-Reset, retry (same cap)
        - 500/502/503: exponential backoff (1s, 2s, 4s), max 3 retries
        - Timeout: retry once with doubled timeout
        - 400/401/404: raise immediately, no retry

        Returns:
            Parsed JSON response body as a dict.

        Raises:
            APIError: On non-retryable errors or when retries are exhausted.
            RateLimitError: When rate-limit retries are exhausted.
        """
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        current_timeout = self.timeout
        server_error_retries = 0
        rate_limit_retries = 0

        while True:
            # Log only the scrubbed URL so credentials in query params never reach logs.
            safe_url = _scrub_url(url)
            logger.debug("%s %s", method, safe_url)

            try:
                response = self._session.request(
                    method,
                    url,
                    params=params,
                    json=json_data,
                    timeout=current_timeout,
                )
            except requests.Timeout:
                logger.warning(
                    "Request timed out: %s %s — retrying with doubled timeout", method, safe_url
                )
                current_timeout *= 2
                # Only retry once for timeout
                response = self._session.request(
                    method,
                    url,
                    params=params,
                    json=json_data,
                    timeout=current_timeout,
                )

            status = response.status_code
            logger.debug("Response status: %d for %s %s", status, method, safe_url)

            if status == 200:
                return response.json()

            # --- Rate limit: 429 ---
            if status == 429:
                retry_after_raw = response.headers.get("Retry-After", "1")
                try:
                    retry_after = max(0, min(int(retry_after_raw), _MAX_RETRY_SLEEP))
                except (ValueError, TypeError):
                    retry_after = 1
                if rate_limit_retries >= _MAX_RATE_LIMIT_RETRIES:
                    raise RateLimitError(
                        status_code=429,
                        message=f"Still rate limited after {_MAX_RATE_LIMIT_RETRIES} retries",
                        url=safe_url,
                        retry_after=retry_after,
                    )
                rate_limit_retries += 1
                logger.warning("429 rate limited on %s — sleeping %ds", safe_url, retry_after)
                time.sleep(retry_after)
                continue  # retry without counting against backoff limit

            # --- Rate limit: 403 with exhausted quota ---
            if status == 403 and response.headers.get("X-RateLimit-Remaining") == "0":
                reset_raw = response.headers.get("X-RateLimit-Reset", "1")
                # X-RateLimit-Reset is an absolute Unix epoch timestamp (per GitHub's
                # docs), not a countdown. Sleeping for the raw value slept for
                # decades in practice — found live during Task 2.2 real-data
                # verification (docs/decisions/0006-agent-email-repo-scanner.md).
                try:
                    reset_epoch = int(reset_raw)
                    sleep_for = max(1, min(reset_epoch - int(time.time()), _MAX_RETRY_SLEEP))
                except (ValueError, TypeError):
                    sleep_for = 1
                if rate_limit_retries >= _MAX_RATE_LIMIT_RETRIES:
                    raise RateLimitError(
                        status_code=403,
                        message=f"Quota still exhausted after {_MAX_RATE_LIMIT_RETRIES} retries",
                        url=safe_url,
                        retry_after=sleep_for,
                    )
                rate_limit_retries += 1
                logger.warning("403 quota exhausted on %s — sleeping %ds", safe_url, sleep_for)
                time.sleep(sleep_for)
                continue  # retry without counting against backoff limit

            # --- Client errors: raise immediately ---
            if status in _CLIENT_ERROR_NO_RETRY:
                try:
                    body = response.json()
                    body_str = str(body)
                except ValueError:
                    body_str = response.text[:200] if response.text else "(empty body)"
                raise APIError(
                    status_code=status,
                    message=f"Client error: {body_str}",
                    url=safe_url,
                )

            # --- Server errors: exponential backoff ---
            if status in _SERVER_ERROR_CODES:
                if server_error_retries >= _MAX_RETRIES:
                    raise APIError(
                        status_code=status,
                        message=f"Server error after {_MAX_RETRIES} retries",
                        url=safe_url,
                    )
                sleep_time = _BACKOFF_BASE * (2**server_error_retries)
                logger.warning(
                    "Server error %d on %s — retry %d/%d in %ds",
                    status,
                    safe_url,
                    server_error_retries + 1,
                    _MAX_RETRIES,
                    sleep_time,
                )
                time.sleep(sleep_time)
                server_error_retries += 1
                continue

            # --- Any other unexpected status ---
            raise APIError(
                status_code=status,
                message="Unexpected response status",
                url=safe_url,
            )
