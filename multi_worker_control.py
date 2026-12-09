"""Crash-safe file coordination for the optional Linux multi-worker runner."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time


current_traffic = ContextVar("current_traffic", default=None)


def read_json(path):
    return json.loads(path.read_bytes())


def sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_json(path, data, *, indent=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            prefix=".crawl-ai-", suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(data, handle, ensure_ascii=False, indent=indent)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            for attempt in range(12):
                try:
                    os.replace(temporary, path)
                    break
                except PermissionError:
                    if attempt == 11:
                        raise
                    time.sleep(0.04)
            sync_directory(path.parent)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


@contextmanager
def exclusive_lock(path, *, blocking=False):
    if os.name == "nt":
        import msvcrt

        lock_path = Path(path)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as handle:
            fd = handle.fileno()
            while True:
                handle.seek(0)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if not blocking:
                        raise BlockingIOError(str(exc)) from exc
                    time.sleep(0.02)
            try:
                yield handle
            finally:
                try:
                    handle.seek(0)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
    else:
        import fcntl

        with Path(path).open("a", encoding="utf-8") as handle:
            flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(handle, flags)
            yield handle


def profile_lock(profile):
    return exclusive_lock(Path(profile).resolve() / ".crawl-ai-profile.lock")


class TrafficPaused(Exception):
    """A request was deferred by coordination, rather than failing."""


class Traffic:
    def __init__(self, root, worker_id, spacing, cooldown, *, maps_slots=1):
        if maps_slots not in (1, 2):
            raise ValueError("Chỉ hỗ trợ một hoặc hai suất điều hướng Maps.")
        self.root = root
        self.worker_id = worker_id
        self.spacing = spacing
        self.cooldown = cooldown
        self.maps_slots = ("maps.lock", "maps-02.lock")[:maps_slots]
        self.metrics_path = root / "workers" / f"worker_{worker_id:02}" / "metrics.json"
        self.metrics = read_json(self.metrics_path) if self.metrics_path.exists() else {
            "maps": 0, "image": 0, "http_429": 0, "http_503": 0, "captcha": 0,
            "image_ok": 0, "request_seconds": 0,
        }
        self.maps_lease = None
        self.vendor = None
        self.activity_path = self.metrics_path.with_name("activity.json")
        self.events_path = self.metrics_path.parent / "logs" / "traffic.jsonl"

    def event(self, action, **details):
        with self.events_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.time(), "event": action, "worker": self.worker_id,
                                     "vendor": self.vendor, **details}, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def activity(self, phase):
        try:
            atomic_json(self.activity_path, {"phase": phase, "vendor": self.vendor, "at": time.time()})
        except OSError:
            pass

    @contextmanager
    def transaction(self):
        with exclusive_lock(self.root / "traffic.lock", blocking=True):
            path = self.root / "traffic.json"
            state = read_json(path)
            before = state.copy()
            yield state
            if state != before:
                atomic_json(path, state)

    def wait_seconds(self):
        state = read_json(self.root / "traffic.json")
        return max(0, max(state["until"], state["next_request"], state["next_maps"]) - time.time())

    async def wait(self):
        await asyncio.sleep(min(5.0, max(0.25, self.wait_seconds())))

    def reserve_maps(self):
        if self.maps_lease is not None:
            raise TrafficPaused
        state = read_json(self.root / "traffic.json")
        if state["review"] or max(state["until"], state["next_maps"], state["next_request"]) > time.time():
            raise TrafficPaused
        # These leases bound active navigation, not ownership of vendor data.
        for slot in self.maps_slots:
            lease = exclusive_lock(self.root / slot)
            try:
                lease.__enter__()
            except BlockingIOError:
                continue
            self.maps_lease = lease
            return
        raise TrafficPaused

    def release_maps(self):
        if self.maps_lease:
            lease, self.maps_lease = self.maps_lease, None
            lease.__exit__(None, None, None)

    def extend(self, deadline, reason):
        if deadline <= time.time():
            return
        with self.transaction() as state:
            changed = deadline > state["until"]
            if changed:
                state.update(until=deadline, recovery=True, reason=reason, worker=self.worker_id)
        if changed:
            self.event("cooldown_extended", until=deadline, reason=reason)

    @contextmanager
    def request(self, phase):
        probe = None
        try:
            with self.transaction() as state:
                now = time.time()
                deadline = max(state["until"], state["next_request"],
                               state["next_maps"] if phase == "maps" else 0)
                if state["review"] or deadline > now:
                    raise TrafficPaused
                if phase == "maps" and self.maps_lease is None:
                    raise TrafficPaused
                if state["recovery"]:
                    lease = exclusive_lock(self.root / "probe.lock")
                    try:
                        lease.__enter__()
                    except BlockingIOError as exc:
                        raise TrafficPaused from exc
                    probe = lease
                if not state["recovery"] and state.get("warmup", 0):
                    state["warmup"] -= 1
                    state["next_request"] = now + max(self.spacing, 1.0)
                if phase == "maps":
                    state["next_maps"] = now + self.spacing
            started = time.monotonic()

            def outcome(failure):
                now = time.time()
                status = failure.status if failure else None
                review = failure.stop_batch if failure else False
                duration = max(0.0, failure.retry_after - time.monotonic()) if failure else 0
                if status in (429, 503):
                    duration = max(duration, self.cooldown)
                if review or duration or probe:
                    with self.transaction() as state:
                        if review and not state["review"]:
                            state["review"] = {
                                "worker": self.worker_id, "vendor": self.vendor, "at": now,
                                "reason": failure.reason, "http_status": status,
                            }
                        if duration:
                            state.update(
                                until=max(state["until"], now + duration), recovery=True,
                                reason=failure.reason, worker=self.worker_id,
                            )
                        elif probe:
                            if not failure and state["until"] <= now:
                                state.update(until=0, recovery=False, warmup=2,
                                             next_request=now + max(self.spacing, 1.0))
                            else:
                                state["next_request"] = now + self.spacing
                    action = "review" if review else "cooldown" if duration else "probe"
                    self.event(action, phase=phase, until=state["until"], http_status=status,
                               reason=failure.reason if failure else None)
                self.metrics[phase] += 1
                self.metrics["request_seconds"] += time.monotonic() - started
                if phase == "image" and not failure:
                    self.metrics["image_ok"] += 1
                if status in (429, 503):
                    self.metrics[f"http_{status}"] += 1
                if review and ("captcha" in failure.reason.lower() or "xác minh" in failure.reason.lower()):
                    self.metrics["captcha"] += 1
                atomic_json(self.metrics_path, self.metrics)

            yield outcome
        finally:
            if probe:
                probe.__exit__(None, None, None)
            if phase == "maps":
                self.release_maps()
