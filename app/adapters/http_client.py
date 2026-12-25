"""Shared HTTP client with retries, per-host pacing, size limits and SSRF validation."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

from ..security import UnsafeURLError, validate_url

RETRY_STATUS = {429, 500, 502, 503, 504}


class HttpError(RuntimeError):
    def __init__(self, message: str, status_code: Optional[int] = None, url: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.url = url


class HttpClient:
    def __init__(self, settings: dict, *, allow_private: bool = False):
        self.settings = settings
        self.allow_private = allow_private
        self.request_delay = float(settings.get("request_delay", 0.4) or 0)
        self.timeout = float(settings.get("request_timeout", 20.0) or 20.0)
        self.user_agent = settings.get("user_agent") or "Mozilla/5.0"
        proxy = (settings.get("proxy_url") or "").strip() or None
        limits = httpx.Limits(max_connections=48, max_keepalive_connections=24)
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(self.timeout, connect=min(10.0, self.timeout)),
            "follow_redirects": True,
            "limits": limits,
            "headers": {"User-Agent": self.user_agent, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7"},
        }
        if proxy:
            try:
                self.client = httpx.Client(proxy=proxy, **kwargs)
            except TypeError:
                self.client = httpx.Client(proxies=proxy, **kwargs)
        else:
            self.client = httpx.Client(**kwargs)
        self._host_lock = threading.Lock()
        self._host_next: dict[str, float] = {}

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass

    def _pace(self, url: str) -> None:
        """Serialize requests per host without starving concurrent workers."""
        if self.request_delay <= 0:
            return
        host = urlparse(url).hostname or ""
        while True:
            with self._host_lock:
                now = time.monotonic()
                nxt = self._host_next.get(host, 0.0)
                if now >= nxt:
                    self._host_next[host] = now + self.request_delay
                    return
                wait = nxt - now
            time.sleep(min(max(wait, 0.005), 2.0))

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[dict] = None,
        params: Optional[dict] = None,
        data: Any = None,
        json: Any = None,
        files: Any = None,
        timeout: Optional[float] = None,
        retries: int = 2,
        referer: str = "",
    ) -> httpx.Response:
        validate_url(url, self.allow_private)
        hdrs = {}
        if referer:
            hdrs["Referer"] = referer
        if headers:
            hdrs.update({k: v for k, v in headers.items() if v is not None})
        attempts = max(1, retries + 1)
        last_exc: Optional[Exception] = None
        for attempt in range(attempts):
            self._pace(url)
            try:
                resp = self.client.request(
                    method,
                    url,
                    headers=hdrs,
                    params=params,
                    data=data,
                    json=json,
                    files=files,
                    timeout=httpx.Timeout(timeout or self.timeout, connect=min(10.0, timeout or self.timeout)),
                )
                if resp.status_code in RETRY_STATUS and attempt < attempts - 1:
                    retry_after = resp.headers.get("Retry-After", "")
                    delay = 1.2 * (attempt + 1)
                    if retry_after.isdigit():
                        delay = min(8.0, max(delay, float(retry_after)))
                    time.sleep(min(delay, 8.0))
                    continue
                if resp.status_code >= 400:
                    raise HttpError(
                        f"HTTP {resp.status_code} for {urlparse(url).netloc}{urlparse(url).path[:60]}",
                        status_code=resp.status_code,
                        url=url,
                    )
                return resp
            except HttpError as exc:
                if exc.status_code in RETRY_STATUS and attempt < attempts - 1:
                    last_exc = exc
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise
            except (httpx.TimeoutException, httpx.TransportError, httpx.ProxyError) as exc:
                last_exc = exc
                if attempt < attempts - 1:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise HttpError(f"网络请求失败: {type(exc).__name__}: {str(exc)[:120]}", url=url) from exc
        raise HttpError(f"请求失败: {last_exc}", url=url)

    def get_text(self, url: str, *, headers: Optional[dict] = None, params: Optional[dict] = None,
                 timeout: Optional[float] = None, retries: int = 2, referer: str = "") -> str:
        resp = self.request("GET", url, headers=headers, params=params, timeout=timeout, retries=retries, referer=referer)
        return resp.text

    def get_json(self, url: str, *, headers: Optional[dict] = None, params: Optional[dict] = None,
                 timeout: Optional[float] = None, retries: int = 2, referer: str = "") -> Any:
        resp = self.request("GET", url, headers=headers, params=params, timeout=timeout, retries=retries, referer=referer)
        return resp.json()

    def post_json(self, url: str, *, headers: Optional[dict] = None, data: Any = None, json: Any = None,
                  files: Any = None, params: Optional[dict] = None, timeout: Optional[float] = None,
                  retries: int = 1, referer: str = "") -> Any:
        resp = self.request("POST", url, headers=headers, data=data, json=json, files=files, params=params,
                            timeout=timeout, retries=retries, referer=referer)
        return resp.json()

    def download_bytes(self, url: str, *, max_mb: Optional[float] = None, headers: Optional[dict] = None,
                       timeout: Optional[float] = None, referer: str = "", retries: int = 1) -> bytes:
        limit = int((max_mb if max_mb is not None else float(self.settings.get("max_download_mb", 30))) * 1024 * 1024)
        validate_url(url, self.allow_private)
        hdrs = {}
        if referer:
            hdrs["Referer"] = referer
        if headers:
            hdrs.update({k: v for k, v in headers.items() if v is not None})
        last_exc: Optional[Exception] = None
        for attempt in range(max(1, retries + 1)):
            self._pace(url)
            try:
                with self.client.stream(
                    "GET", url, headers=hdrs,
                    timeout=httpx.Timeout(timeout or self.timeout, connect=min(10.0, timeout or self.timeout)),
                ) as resp:
                    if resp.status_code in RETRY_STATUS and attempt < retries:
                        time.sleep(1.0 * (attempt + 1))
                        continue
                    if resp.status_code >= 400:
                        raise HttpError(f"下载图片失败 HTTP {resp.status_code}", status_code=resp.status_code, url=url)
                    total = 0
                    chunks: list[bytes] = []
                    for chunk in resp.iter_bytes(65536):
                        total += len(chunk)
                        if total > limit:
                            raise HttpError("图片超过大小限制", url=url)
                        chunks.append(chunk)
                    return b"".join(chunks)
            except HttpError:
                raise
            except (httpx.TimeoutException, httpx.TransportError, httpx.ProxyError) as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise HttpError(f"下载图片失败: {type(exc).__name__}", url=url) from exc
        raise HttpError(f"下载失败: {last_exc}", url=url)

    def download_to_file(self, url: str, dest: str | Path, *, max_mb: Optional[float] = None,
                         headers: Optional[dict] = None, timeout: Optional[float] = None,
                         referer: str = "", cancel_event: Any = None, retries: int = 1) -> Path:
        limit = int((max_mb if max_mb is not None else float(self.settings.get("max_download_mb", 30))) * 1024 * 1024)
        dest_path = Path(dest)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        validate_url(url, self.allow_private)
        hdrs = {}
        if referer:
            hdrs["Referer"] = referer
        if headers:
            hdrs.update({k: v for k, v in headers.items() if v is not None})
        last_exc: Optional[Exception] = None
        tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
        for attempt in range(max(1, retries + 1)):
            self._pace(url)
            try:
                with self.client.stream(
                    "GET", url, headers=hdrs,
                    timeout=httpx.Timeout(timeout or self.timeout, connect=min(10.0, timeout or self.timeout)),
                ) as resp:
                    if resp.status_code >= 400:
                        raise HttpError(f"下载失败 HTTP {resp.status_code}", status_code=resp.status_code, url=url)
                    total = 0
                    with open(tmp_path, "wb") as fh:
                        for chunk in resp.iter_bytes(131072):
                            if cancel_event is not None and cancel_event.is_set():
                                raise HttpError("cancelled", url=url)
                            total += len(chunk)
                            if total > limit:
                                raise HttpError("文件超过大小限制", url=url)
                            fh.write(chunk)
                tmp_path.replace(dest_path)
                return dest_path
            except HttpError:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
                raise
            except (httpx.TimeoutException, httpx.TransportError, httpx.ProxyError) as exc:
                last_exc = exc
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
                if attempt < retries:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise HttpError(f"下载文件失败: {type(exc).__name__}", url=url) from exc
        raise HttpError(f"下载文件失败: {last_exc}", url=url)