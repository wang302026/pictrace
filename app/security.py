"""Security helpers: SSRF guard, filename sanitisation, optional basic auth."""
from __future__ import annotations

import base64
import hmac
import ipaddress
import re
import socket
import unicodedata
from pathlib import Path
from urllib.parse import urlparse

from .config import AppConfig


class UnsafeURLError(ValueError):
    pass


def validate_url(url: str, allow_private: bool = False) -> str:
    """Only allow http(s) URLs; reject loopback/private/link-local targets unless opted in."""
    if not url or not isinstance(url, str):
        raise UnsafeURLError("empty url")
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError(f"unsupported scheme: {parsed.scheme}")
    host = parsed.hostname
    if not host:
        raise UnsafeURLError("missing host")
    if allow_private:
        return url
    if host.lower() in {"localhost", "localhost.localdomain"}:
        raise UnsafeURLError("loopback host blocked")
    # Literal IP first (no DNS query)
    try:
        ip = ipaddress.ip_address(host)
        if _is_forbidden_ip(ip):
            raise UnsafeURLError("private/loopback IP blocked")
        return url
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"DNS lookup failed: {host}") from exc
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if _is_forbidden_ip(ip):
            raise UnsafeURLError("host resolves to private/loopback IP")
    return url


def _is_forbidden_ip(ip: ipaddress._BaseAddress) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


_SAFE_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+")


def sanitize_component(value: str, default: str = "item", max_len: int = 48) -> str:
    value = unicodedata.normalize("NFKC", value or "").strip()
    value = _SAFE_RE.sub("_", value).strip("._")
    return (value or default)[:max_len]


def safe_join(base: Path, relative: str) -> Path:
    """Resolve a path under base, refusing traversal."""
    base = base.resolve()
    target = (base / relative).resolve()
    if target != base and base not in target.parents:
        raise UnsafeURLError("path traversal blocked")
    return target


def make_http_basic_validator(config: AppConfig):
    expected_user = config.auth_user or ""
    expected_pass = config.auth_password or ""
    if not expected_user:
        return None

    def _valid(auth_header: str | None) -> bool:
        if not auth_header or not auth_header.startswith("Basic "):
            return False
        try:
            raw = base64.b64decode(auth_header.split(" ", 1)[1]).decode("utf-8")
        except Exception:
            return False
        if ":" not in raw:
            return False
        user, pwd = raw.split(":", 1)
        return hmac.compare_digest(user, expected_user) and hmac.compare_digest(pwd, expected_pass)

    return _valid