"""HTTP helper kecil di atas urllib (tanpa dependency).

Request GET di-retry otomatis dengan exponential backoff untuk error jaringan
sementara dan status 429/5xx (menghormati header Retry-After).
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_HEADERS = {
    "User-Agent": "btc-updown-paper/1.0",
    "Accept": "application/json",
}

RETRY_STATUS = {429, 500, 502, 503, 504}


class HttpError(RuntimeError):
    def __init__(self, status: int, url: str, body: str = ""):
        self.status = status
        self.url = url
        self.body = body
        super().__init__(f"HTTP {status} untuk {url}")


def _build_url(url: str, params: dict | None) -> str:
    if not params:
        return url
    clean = {k: v for k, v in params.items() if v is not None}
    qs = urllib.parse.urlencode(clean)
    return url + ("&" if "?" in url else "?") + qs


def _retry_after(exc: urllib.error.HTTPError) -> float | None:
    try:
        value = exc.headers.get("Retry-After")
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _read(req: urllib.request.Request, timeout: float, retries: int = 3) -> str:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:500]
            except Exception:  # noqa: BLE001 - best effort only
                pass
            last_error = HttpError(exc.code, req.full_url, body)
            if exc.code in RETRY_STATUS and attempt < retries:
                wait = _retry_after(exc) or min(2 ** attempt, 8)
                time.sleep(wait)
                continue
            raise last_error from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(min(2 ** attempt, 8))
                continue
            raise
    raise last_error  # pragma: no cover - loop selalu return/raise


def get_json(url: str, params: dict | None = None, headers: dict | None = None,
             timeout: float = 20, retries: int = 3):
    req = urllib.request.Request(
        _build_url(url, params), headers={**DEFAULT_HEADERS, **(headers or {})}
    )
    return json.loads(_read(req, timeout, retries))


def post_json(url: str, payload: dict, headers: dict | None = None,
              timeout: float = 20, retries: int = 1):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={**DEFAULT_HEADERS, "Content-Type": "application/json", **(headers or {})},
    )
    return json.loads(_read(req, timeout, retries))


def post_form(url: str, fields: dict, timeout: float = 20, retries: int = 1):
    data = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={**DEFAULT_HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
    )
    return json.loads(_read(req, timeout, retries))
