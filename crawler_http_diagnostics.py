from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


BODY_SCAN_BYTES = 4096
DIAGNOSTIC_HEADERS = (
    "server", "via", "retry-after", "proxy-status", "content-type", "content-length",
    "x-envoy-upstream-service-time", "x-envoy-overloaded", "x-envoy-ratelimited",
    "x-envoy-response-flags", "x-envoy-response-code-details",
    "x-cache", "x-squid-error", "x-mitmproxy-blocked-reason", "x-request-id",
)
ERROR_PHRASES = (
    "upstream connect error", "disconnect/reset before headers", "connection termination",
    "upstream request timeout", "no healthy upstream", "request size too large",
    "average request size too large", "proxy error", "bad gateway", "gateway timeout",
    "rate limit exceeded", "connection timeout",
    "service unavailable", "temporarily unavailable", "too many requests",
    "unusual traffic", "server is temporarily unable to service your request",
    "connection refused", "connection reset", "network is unreachable", "timed out",
    "certificate verify failed", "certificate_verify_failed",
)


def _safe_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
    except ValueError:
        return "[invalid URL]"
    if parsed.scheme not in ("http", "https") or not re.fullmatch(r"[a-z0-9.-]+", host):
        return "[invalid URL]"
    origin = f"{parsed.scheme}://{host}"
    if re.fullmatch(r"lh[0-9]+\.googleusercontent\.com", host) and re.fullmatch(
        r"/(?:(?:grass-cs|gps-cs-s|geougc-cs|p)/)?[A-Za-z0-9_-]{1,500}(?:=[sw]\d+[a-zA-Z0-9_-]{0,40})?",
        parsed.path,
    ):
        return origin + parsed.path
    if host == "www.google.com" and parsed.path.startswith("/maps/"):
        return origin + "/maps/…"
    return origin


def _safe_headers(headers) -> dict[str, str]:
    normalized = {key.lower(): value for key, value in headers.items() if key.lower() in DIAGNOSTIC_HEADERS}
    safe = {}
    for key, raw in normalized.items():
        value = raw.strip()
        if key == "proxy-status":
            # RFC 9209 details and target fields may contain hostnames or secrets.
            value = "; ".join(re.findall(r"(?:^|[;,]\s*)(error=[a-z0-9_]+)", value, re.IGNORECASE))
        elif key == "content-type":
            value = value.split(";", 1)[0].strip()
        elif key == "x-request-id" and not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value, re.IGNORECASE
        ):
            continue
        if re.fullmatch(r"[A-Za-z0-9 .,/():;=_+-]{1,160}", value) and not re.search(
            r"(?i)://|\b(?:bearer|basic)\s+|(?:cookie|secret|token|authorization|password|api[-_]?key)\s*[:=]",
            value,
        ):
            safe[key] = value
    return safe


def _safe_excerpt(text: str) -> str:
    # Keep literal error phrases only, even for HTML, JSON, and exception messages.
    lower = text.lower()
    return " | ".join(phrase for phrase in ERROR_PHRASES if phrase in lower)


@dataclass(frozen=True)
class HttpDiagnostics:
    path: Path
    vendor_stt: str | int | None = None
    attempt: int = 1

    @classmethod
    def beside_log(cls, log_file: str, vendor_stt: str | int | None, attempt: int) -> "HttpDiagnostics":
        return cls(Path(log_file).with_name("http_diagnostics.jsonl"), vendor_stt, attempt)

    def record(
        self, *, phase: str, url: str, elapsed_ms: float, status: int | None = None,
        headers=None, body: bytes | None = None, final_url: str | None = None,
        exception: BaseException | None = None, category: str | None = None,
        error_type: str | None = None,
    ) -> None:
        response_headers = _safe_headers(headers) if headers is not None else {}
        sample = body[:BODY_SCAN_BYTES] if body is not None else b""
        content_type = response_headers.get("content-type", "").lower()
        is_text = (
            not content_type or content_type.startswith("text/") or "json" in content_type
            or sample.lstrip().startswith(b"<")
        )
        record = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "vendor_stt": self.vendor_stt,
            "attempt": self.attempt,
            "phase": phase,
            "category": category,
            "url": _safe_url(url),
            "final_url": _safe_url(final_url) if final_url else None,
            "status": status,
            "elapsed_ms": round(elapsed_ms, 1),
            "response_headers": response_headers,
            "response_body_excerpt": _safe_excerpt(sample.decode("utf-8", "replace")) if is_text else "",
            "response_body_bytes": len(body) if body is not None else None,
            "body_scan_limit_bytes": BODY_SCAN_BYTES,
            "error_type": error_type,
            "exception": type(exception).__name__ if exception is not None else None,
            "exception_excerpt": _safe_excerpt(str(exception)[:BODY_SCAN_BYTES]) if exception is not None else "",
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            logging.getLogger(__name__).warning("Không ghi được log chẩn đoán HTTP.")
