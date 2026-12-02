import http.client
import json
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from email.message import Message
from typing import Any

from devperf import config
from devperf.ui import err

RETRY_CODES = {429, 500, 502, 503, 504}


class HttpError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, headers: Message | None = None):
        super().__init__(message)
        self.status = status
        self.headers = headers  # the error response's, when there was one (X-GitHub-SSO…)


def cli_token(cmd: list[str]) -> str:
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0 or not out.stdout.strip():
        raise HttpError(
            f"couldn't get a token from `{' '.join(cmd[:2])}` — run `devperf setup doctor`"
        )
    return out.stdout.strip()


class Client:
    def __init__(self, base: str, headers: dict[str, str], retries: int = 5):
        self.base = base.rstrip("/")
        self.headers = headers
        self.retries = retries

    def url(self, path: str, params: dict[str, Any] | None = None) -> str:
        url = path if path.startswith("http") else f"{self.base}/{path.lstrip('/')}"
        if params:
            sep = "&" if "?" in url else "?"
            url += sep + urllib.parse.urlencode(params, safe="$")
        return url

    def get(self, path: str, params: dict[str, Any] | None = None) -> tuple[Any, Message]:
        return self._request("GET", self.url(path, params))

    def post(self, path: str, body: Any) -> tuple[Any, Message]:
        return self._request("POST", self.url(path), json.dumps(body).encode())

    def _request(self, method: str, url: str, data: bytes | None = None) -> tuple[Any, Message]:
        headers = {**self.headers, **({"Content-Type": "application/json"} if data else {})}
        for attempt in range(self.retries):
            if config.get("verbose"):
                err.print(f"🌐 {method} {url}", style="dim")
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    body = resp.read()
                    headers = resp.headers
                if not body:
                    return None, headers
                try:
                    return json.loads(body), headers
                except json.JSONDecodeError:
                    # ADO occasionally answers 200 with an HTML page (sign-in / throttle) — retry
                    snippet = body[:120].decode(errors="replace").split()
                    if attempt < self.retries - 1:
                        wait = 2 ** (attempt + 2)
                        err.print(f"🌐 non-JSON 200 on {method} {url} — retrying in {wait}s")
                        err.print(f"   {' '.join(snippet)[:120]}", style="dim")
                        time.sleep(wait)
                        continue
                    raise HttpError(f"{method} {url}: non-JSON response: {snippet}") from None
            except urllib.error.HTTPError as e:
                limited = e.code == 403 and (
                    e.headers.get("x-ratelimit-remaining") == "0" or e.headers.get("Retry-After")
                )
                if (e.code in RETRY_CODES or limited) and attempt < self.retries - 1:
                    wait = _wait_seconds(e.headers, attempt)
                    err.print(f"🌐 {e.code} on {method} {url} — retrying in {wait:.0f}s")
                    time.sleep(wait)
                    continue
                detail = e.read()[:300].decode(errors="replace")
                raise HttpError(f"{e.code} {method} {url}: {detail}", e.code, e.headers) from e
            # URLError, timeouts and connection resets mid-read are all OSError subclasses
            except (OSError, http.client.HTTPException) as e:
                if attempt < self.retries - 1:
                    wait = 2**attempt
                    err.print(f"🌐 {type(e).__name__} on {method} {url} — retrying in {wait}s")
                    time.sleep(wait)
                    continue
                raise HttpError(f"{method} {url}: {e}") from e
        raise HttpError(f"{method} {url}: retries exhausted")


def _wait_seconds(headers: Message, attempt: int) -> float:
    if retry_after := headers.get("Retry-After"):
        return min(float(retry_after), 300)
    if reset := headers.get("x-ratelimit-reset"):
        return min(max(float(reset) - time.time(), 1), 300)
    return float(2**attempt)


def link_next(headers: Message) -> str | None:
    for part in (headers.get("Link") or "").split(","):
        if 'rel="next"' in part:
            return part[part.index("<") + 1 : part.index(">")]
    return None


def paginate_github(client: Client, path: str, params: dict[str, Any]) -> Iterator[Any]:
    data, headers = client.get(path, params)
    yield from data
    while nxt := link_next(headers):
        data, headers = client.get(nxt)
        yield from data
