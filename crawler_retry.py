from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import os
import random
import time


MAX_RETRIES = 3
RETRY_DELAY = 5.0
RETRY_JITTER = 1.0
TRANSIENT_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}


def is_verification_challenge(reason: str) -> bool:
    reason = reason.lower()
    return "captcha" in reason or "xác minh" in reason


def retry_after_deadline(header: str | None, now: datetime | None = None) -> float:
    """Convert HTTP Retry-After to a monotonic deadline for this process."""
    if not header:
        return 0.0
    try:
        if header.strip().isascii() and header.strip().isdigit():
            delay = float(header.strip())
        else:
            date = parsedate_to_datetime(header)
            delay = (date - (now or datetime.now(timezone.utc))).total_seconds()
    except (OverflowError, TypeError, ValueError):
        return 0.0
    return time.monotonic() + max(0.0, delay) if math.isfinite(delay) else 0.0


@dataclass(frozen=True)
class CrawlFailure:
    reason: str
    error_type: str
    retryable: bool = False
    status: int | None = None
    retry_after: float = 0.0
    stop_batch: bool = False

    @property
    def requires_worker_review(self) -> bool:
        return self.stop_batch and is_verification_challenge(self.reason)

    @property
    def uses_shared_http_cooldown(self) -> bool:
        return self.status in (429, 503) and not self.requires_worker_review

    def defer_remaining_images(self) -> bool:
        return (
            self.stop_batch or self.status == 429 or self.error_type == "gateway_upstream"
            or self.retry_after > time.monotonic()
        )


def verification_failure(reason: str, status: int | None, retry_after: str | None) -> CrawlFailure:
    return CrawlFailure(reason, "blocked", status=status, retry_after=retry_after_deadline(retry_after), stop_batch=True)


def http_failure(status: int, retry_after: str | None = None, *, error_body: str = "") -> CrawlFailure:
    names = {403: "Forbidden", 429: "Too Many Requests", 503: "Service Unavailable"}
    reason = f"HTTP {status}" + (f" ({names[status]})" if status in names else "")
    error_type = "blocked" if status in (403, 429) else "http_error"
    lower = error_body.lower()
    if status == 503 and any(phrase in lower for phrase in (
        "upstream connect error", "disconnect/reset before headers", "no healthy upstream",
    )):
        reason += " - gateway không kết nối được upstream"
        error_type = "gateway_upstream"
    return CrawlFailure(
        reason,
        error_type,
        retryable=status in TRANSIENT_HTTP_STATUSES,
        status=status,
        retry_after=retry_after_deadline(retry_after) if status in TRANSIENT_HTTP_STATUSES else 0.0,
        stop_batch=status == 403,
    )


def connection_failure(message: str) -> CrawlFailure:
    lower = message.lower().split("code context:", 1)[0]
    if any(marker in lower for marker in ("err_cert_", "err_ssl_", "certificate_verify_failed")):
        return CrawlFailure(message, "tls_error")
    if "timeout" in lower or "timed out" in lower:
        return CrawlFailure(message, "timeout", retryable=True)
    if any(marker in lower for marker in (
        "err_connection_", "err_internet_disconnected", "err_network_changed", "err_name_not_resolved",
        "err_timed_out", "err_proxy_connection_failed", "err_tunnel_connection_failed",
        "connection reset", "connection refused", "network is unreachable",
        "target page, context or browser has been closed", "cdp endpoint",
    )):
        return CrawlFailure(message, "network", retryable=True)
    return CrawlFailure(message, "scrape_error")


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = MAX_RETRIES
    delay: float = RETRY_DELAY
    jitter: float = RETRY_JITTER

    @classmethod
    def from_config(cls, config: dict) -> "RetryPolicy":
        return cls(
            max_retries=max(0, int(config.get("max_retries", MAX_RETRIES))),
            delay=max(0.0, float(config.get("backoff_base_sec", RETRY_DELAY))),
            jitter=max(0.0, float(config.get("retry_jitter_sec", RETRY_JITTER))),
        )

    def delay_for(self, attempt: int, retry_after: float = 0.0, *, rate_limited: bool = False) -> float:
        # Bound the local exponential backoff, never shorten a server deadline.
        base = self.delay
        if rate_limited and base == 0:
            base = RETRY_DELAY
        return max(base * (2 ** min(attempt, 8)), retry_after - time.monotonic(), 0.0) + random.uniform(0, self.jitter)


@dataclass
class VendorAttempt:
    """Transient retry state. Image indexes and the original checkpoint are separate."""

    payload: dict | None = None
    failure: CrawlFailure | None = None
    permanent_images: dict[tuple[str, str], CrawlFailure] = field(default_factory=dict)


def record_vendor_failure(log_file: str, vendor: dict, reason: str, retries: int) -> None:
    path = os.path.join(os.path.dirname(os.path.abspath(log_file)), "failed_vendors.jsonl")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    record = {
        "stt": vendor.get("stt"),
        "title": vendor["title"],
        "url": vendor["url"],
        "reason": reason,
        "retries": retries,
    }
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
