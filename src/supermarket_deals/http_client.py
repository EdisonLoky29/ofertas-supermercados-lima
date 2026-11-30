"""Lightweight stdlib HTTP client with gzip support and optional curl.exe fallback."""

from __future__ import annotations

import gzip
import http.cookiejar
import json
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-PE,es;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip",
}


@dataclass(slots=True)
class HttpResponse:
    """Normalized HTTP response."""

    status_code: int
    text: str

    def json(self) -> Any:
        """Decode body as JSON."""
        return json.loads(self.text)


class HttpClient:
    """Session-aware HTTP client using Python stdlib with curl.exe fallback on 403."""

    def __init__(self, timeout: float = 10.0, use_curl_fallback: bool = True) -> None:
        self.timeout = timeout
        self.has_curl = use_curl_fallback and shutil.which("curl.exe") is not None
        self._prefer_curl = False
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar)
        )

    def get(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        """Send an HTTP GET request and return an HttpResponse."""
        full_url = url
        if params:
            query = urllib.parse.urlencode(params)
            sep = "&" if "?" in url else "?"
            full_url = f"{url}{sep}{query}"
        return self._request("GET", full_url, headers=headers)

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        """Send an HTTP POST request with a JSON body."""
        merged_headers = {"Content-Type": "application/json", **(headers or {})}
        body = json.dumps(payload).encode("utf-8")
        return self._request("POST", url, data=body, headers=merged_headers)

    def _request(
        self,
        method: str,
        url: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        merged = {**DEFAULT_HEADERS, **(headers or {})}
        if self._prefer_curl and self.has_curl:
            curl_resp = self._curl_request(method, url, data=data, headers=merged)
            if curl_resp is not None:
                return curl_resp

        req = urllib.request.Request(url, data=data, headers=merged, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return HttpResponse(
                    status_code=resp.status,
                    text=raw.decode("utf-8", errors="replace"),
                )
        except urllib.error.HTTPError as exc:
            if exc.code == 403 and self.has_curl:
                curl_resp = self._curl_request(method, url, data=data, headers=merged)
                if curl_resp is not None:
                    if curl_resp.status_code != 403:
                        self._prefer_curl = True
                    return curl_resp
            raw = exc.read() if exc.fp else b""
            return HttpResponse(
                status_code=exc.code,
                text=raw.decode("utf-8", errors="replace"),
            )

    def _curl_request(
        self,
        method: str,
        url: str,
        data: bytes | None,
        headers: dict[str, str],
    ) -> HttpResponse | None:
        cmd = [
            "curl.exe",
            "-sS",
            "-L",
            "--compressed",
            "--connect-timeout",
            "5",
            "--max-time",
            str(int(self.timeout)),
            "-X",
            method,
            "-w",
            "\n__STATUS__:%{http_code}",
        ]
        for key, value in headers.items():
            if key.lower() == "accept-encoding":
                continue
            cmd.extend(["-H", f"{key}: {value}"])
        if data is not None:
            cmd.extend(["--data-raw", data.decode("utf-8")])
        cmd.append(url)

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout + 3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None

        marker = "\n__STATUS__:"
        if marker not in proc.stdout:
            return None
        body, status_str = proc.stdout.rsplit(marker, 1)
        try:
            status_code = int(status_str.strip())
        except ValueError:
            return None
        if status_code == 0:
            return None
        return HttpResponse(status_code=status_code, text=body)
