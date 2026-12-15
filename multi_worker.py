"""Run an opt-in Crawl_Ai batch with one to three isolated workers (Windows / Linux)."""

import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack
import ctypes
from hashlib import file_digest, sha256
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from tempfile import TemporaryDirectory
import time
import traceback
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit
import psutil

from crawler_retry import is_verification_challenge
from multi_worker_control import (
    Traffic,
    atomic_json,
    current_traffic,
    exclusive_lock,
    is_transient_io,
    profile_lock,
    read_json,
    retry_file_io,
    sync_directory,
    worker_review_path,
)


VERSION = 1
REPO = Path(__file__).resolve().parent
STATE_NAME = "state.json"
DIRECT_STORAGE = "direct_merged"


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def cache_directory(root, name):
    base = os.environ.get("CRAWL_AI_LOCAL_CACHE")
    if base:
        return Path(base).resolve() / root.name / name
    return root / name


def worker_dir(root, worker_id):
    return root / "workers" / f"worker_{worker_id:02}"


def read_if_present(path, default):
    try:
        return read_json(path)
    except FileNotFoundError:
        return default


def place_keys(url):
    """Use Maps IDs and retain a canonical URL as a fallback for short links."""
    parts = urlsplit(url)
    path = unquote(parts.path).rstrip("/")
    query = parse_qs(parts.query, keep_blank_values=True)
    host = (parts.hostname or "").lower()
    google = host in ("google.com", "www.google.com", "maps.google.com") or (
        host.startswith(("www.google.", "maps.google.")) and host.count(".") <= 3
    )
    ids = set()
    if google:
        # The last !1s hex pair is the active place in photo/review deep links.
        hex_ids = re.findall(r"!1s0x[\da-f]+:0x([\da-f]+)", path, re.I)
        if hex_ids:
            ids.add(("cid", str(int(hex_ids[-1], 16))))
        for cid in query.get("cid", []) + query.get("ludocid", []):
            if cid.isascii() and cid.isdecimal():
                ids.add(("cid", str(int(cid))))
        for key in ("place_id", "query_place_id"):
            ids.update(("place_id", item.removeprefix("place_id:")) for item in query.get(key, []) if item)
        ids.update(("place_id", item) for item in re.findall(r"!1s(ChIJ[\w-]+)", path))
        knowledge_ids = re.findall(r"!16s(/g/[\w-]+)", path)
        if knowledge_ids:
            ids.add(("google_entity", knowledge_ids[-1]))
        for key in ("authuser", "hl", "entry", "g_ep", "g_st", "ved", "utm_source"):
            query.pop(key, None)
        if host in ("google.com", "www.google.com", "maps.google.com"):
            host = "google.com"
    canonical = tuple(sorted((key, tuple(values)) for key, values in query.items()))
    return ids | {("url", host, parts.port, path, canonical)}


def partition(vendors, workers, *, start_index=1):
    unique, duplicates, seen = [], [], {}
    for source_index, vendor in enumerate(vendors, start_index):
        keys = place_keys(vendor["url"])
        matches = {seen[key] for key in keys if key in seen}
        if len(matches) > 1:
            raise ValueError(f"Định danh địa điểm mâu thuẫn tại vị trí {source_index}.")
        if matches:
            first = matches.pop()
            duplicates.append({"source_index": source_index, "first": first, "stt": vendor["stt"]})
        else:
            first = source_index
            unique.append((source_index, vendor))
        seen.update(dict.fromkeys(keys, first))
    if len(unique) < workers:
        raise ValueError("Số nhà hàng duy nhất ít hơn số worker.")
    size, remainder = divmod(len(unique), workers)
    groups, offset = [], 0
    for i in range(workers):
        end = offset + size + (i < remainder)
        groups.append(unique[offset:end])
        offset = end
    return groups, duplicates


def source_config(args):
    import json_crawler as batch

    if not args.config.is_file():
        raise ValueError("Cần một tệp --config hợp lệ.")
    config = batch.load_config(str(args.config))
    if args.input is None:
        raw_input = Path(config.get("input_json", "data/input/vendors.json"))
        args.input = raw_input if raw_input.is_absolute() else (REPO / raw_input)
    args.input = args.input.resolve()
    if not args.input.is_file():
        raise ValueError(f"Không tìm thấy tệp danh sách nguồn: {args.input}")
    if not config["resume"] or config["test_mode"] or not (config["enable_menu"] or config["enable_general"]):
        raise ValueError("Cần bật resume, tắt test_mode và bật ít nhất một nhóm ảnh.")
    with open(args.input, "r", encoding="utf-8") as handle:
        raw_data = json.load(handle)
    if not isinstance(raw_data, list):
        raise ValueError(f"Dữ liệu JSON đầu vào phải là một danh sách (list): {args.input}")
    from_index = getattr(args, "from_index", None) or 1
    if from_index < 1:
        raise ValueError("--from-index phải >= 1.")
    if from_index > len(raw_data):
        raise ValueError(f"--from-index ({from_index}) vượt quá số bản ghi trong JSON ({len(raw_data)}).")
    start = from_index - 1
    end = start + args.limit if args.limit is not None else None
    selected_raw = raw_data[start:end]

    vendors, invalid = [], 0
    seen_stts, seen_names = {}, {}
    for json_idx, item in enumerate(selected_raw, from_index):
        if not isinstance(item, dict):
            invalid += 1
            print(f"[SKIP_INVALID] Bản ghi #{json_idx} (stt='') không phải object JSON hợp lệ.", file=sys.stderr)
            continue
        raw_stt = item.get("stt")
        stt = str(raw_stt).strip() if raw_stt is not None else ""
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        missing = [k for k, v in (("stt", stt), ("title", title), ("url", url)) if not v]
        if missing:
            invalid += 1
            print(
                f"[SKIP_INVALID] Bản ghi #{json_idx} (stt={stt}) thiếu {', '.join(repr(m) for m in missing)}.",
                file=sys.stderr,
            )
            continue
        if not url.lower().startswith(("http://", "https://")):
            invalid += 1
            print(f"[SKIP_INVALID] Bản ghi #{json_idx} (stt={stt}) có 'url' không hợp lệ.", file=sys.stderr)
            continue
        name = batch.sanitize_vendor_name(title)
        if name in (".", "..") or "\0" in name:
            raise ValueError(f"Tên thư mục không hợp lệ tại STT {stt}.")
        vendor = {
            "stt": stt,
            "title": title,
            "url": url,
            "phone": str(item.get("phone") or "").strip(),
            "address": str(item.get("address") or "").strip(),
            "cuisineType": str(item.get("cuisineType") or "").strip(),
        }
        if stt in seen_stts:
            raise ValueError(f"Phát hiện STT trùng '{stt}' tại vị trí JSON #{json_idx} (trùng với #{seen_stts[stt]}).")
        out_name = merged_vendor_name(vendor)
        if out_name.casefold() in seen_names:
            raise ValueError(f"Trùng tên thư mục '{out_name}' tại STT {stt} (vị trí JSON #{json_idx}).")
        seen_stts[stt] = json_idx
        seen_names[out_name.casefold()] = json_idx
        vendors.append(vendor)
    return config, vendors, invalid


def choose_ports(count):
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(count)]
        for listener in sockets:
            listener.bind(("127.0.0.1", 0))
        return [listener.getsockname()[1] for listener in sockets]


def merged_vendor_name(vendor):
    from json_crawler import sanitize_vendor_name

    raw_stt = str(vendor.get("stt") or "").strip()
    stt = re.sub(r"[\x00-\x1f]", "", sanitize_vendor_name(raw_stt)).rstrip(" .")
    if not stt:
        raise ValueError("Thiếu STT hợp lệ để đặt tên thư mục.")
    title = re.sub(r"[\x00-\x1f]", "", sanitize_vendor_name(vendor["title"]))
    title = title.encode("utf-8")[:180].decode("utf-8", errors="ignore").rstrip(" .")
    return f"{stt} - {title or 'Restaurant'}"


def guest_profiles(root):
    # Colab may replace the VM. Keep browser state outside the mounted Drive.
    key = sha256(os.fsencode(root.resolve())).hexdigest()[:24]
    return REPO / "data" / "multi_worker" / "guest-profiles" / key


def prepare(root, args):
    saved_worker_data = ("state.json", "state.flags", "checkpoint.json", "output")
    merged = root / "merged"
    if merged.exists() or merged.is_symlink() or any(
        path.name in saved_worker_data for path in (root / "workers").glob("worker_*/*")
    ):
        raise ValueError("Đã có dữ liệu phiên cũ. Cần khôi phục manifest trước khi tạo phiên.")
    if args.input is None and args.config.is_file():
        raw_cfg = read_json(args.config)
        if isinstance(raw_cfg, dict) and raw_cfg.get("input_json"):
            raw_input = Path(raw_cfg["input_json"])
            args.input = raw_input if raw_input.is_absolute() else (REPO / raw_input)
    input_before = digest(args.input) if args.input and args.input.is_file() else None
    from_index = getattr(args, "from_index", None) or 1
    config, vendors, invalid = source_config(args)
    if digest(args.input) != input_before:
        raise ValueError("Danh sách nguồn thay đổi trong lúc đọc.")
    groups, duplicates = partition(vendors, args.workers, start_index=from_index)
    guest = getattr(args, "guest", False)
    if guest:
        profiles = guest_profiles(root)
    elif args.profiles_dir is not None:
        profiles = args.profiles_dir
    elif (root / "profiles").is_dir():
        profiles = root / "profiles"
    else:
        default_profiles = Path(config.get("multi_worker_profiles_dir", "data/multi_worker/local-profiles"))
        profiles = default_profiles if default_profiles.is_absolute() else (REPO / default_profiles)
    profiles = profiles.resolve()
    profile_dirs = [profiles / f"chrome_profile_worker_{i:02}" for i in range(1, args.workers + 1)]
    config.pop("guest_profile", None)
    if guest:
        config["guest_profile"] = True
    elif any(p.is_symlink() or not (p / ".activated").is_file() for p in profile_dirs):
        missing = [str(p) for p in profile_dirs if p.is_symlink() or not (p / ".activated").is_file()]
        raise ValueError("Cần kích hoạt thủ công profile riêng: " + ", ".join(missing))
    ports = choose_ports(args.workers)
    (root / "assignments").mkdir(exist_ok=True)
    manifests = []
    direct = True
    for worker_id, (group, profile, port) in enumerate(zip(groups, profile_dirs, ports), 1):
        name = f"worker_{worker_id:02}"
        directory = worker_dir(root, worker_id)
        logs = directory / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        vendors_path = directory / "vendors.json"
        cfg_path = directory / "config.json"
        assignments = root / "assignments" / f"{name}.json"
        atomic_json(vendors_path, [vendor for _, vendor in group])
        assigned = [
            {"local_index": index, "source_index": source_index, "vendor": vendor}
            for index, (source_index, vendor) in enumerate(group, 1)
        ]
        storage_config = {"output_dir": str(directory / "output")}
        if direct:
            for entry in assigned:
                entry["output_name"] = merged_vendor_name(entry["vendor"])
            storage_config = {
                "output_dir": str(merged), "vendor_output_names": [entry["output_name"] for entry in assigned],
            }
        atomic_json(assignments, assigned)
        atomic_json(cfg_path, {**config, **storage_config, "input_json": str(vendors_path), "isolated_vendor_output": True,
                              "flag_file": str(directory / "checkpoint.json"),
                              "log_file": str(logs / "crawler.log"), "popup_log": False})
        manifests.append({
            "id": worker_id, "count": len(group), "assignments": str(assignments.relative_to(root)),
            "assignment_sha256": digest(assignments), "input_sha256": digest(vendors_path),
            "config_sha256": digest(cfg_path),
            "profile": str(profile), "cdp_port": port, "status": "ready", "pid": None,
        })
    traffic = {"until": 0, "next_maps": 0, "next_request": 0, "recovery": False, "review": None,
               "reason": None, "worker": None}
    atomic_json(root / "traffic.json", traffic)
    manifest = {
        "version": VERSION, "batch_id": root.name, "started_at": time.time(), "source": str(args.input),
        "source_sha256": input_before, "from_index": from_index, "total": len(vendors), "invalid": invalid, "duplicates": duplicates,
        "worker_count": len(manifests), "workers": manifests, "status": "ready", "merge": {"status": "pending"},
    }
    if direct:
        manifest["storage"] = DIRECT_STORAGE
    atomic_json(root / "manifest.json", manifest)
    return manifest


def verify_worker(root, worker, *, require_profile=True):
    directory = worker_dir(root, worker["id"])
    for name, expected in (
        (directory / "vendors.json", worker["input_sha256"]),
        (directory / "config.json", worker["config_sha256"]),
        (root / worker["assignments"], worker["assignment_sha256"]),
    ):
        if digest(name) != expected:
            raise ValueError(f"Dữ liệu đã chốt của worker {worker['id']} bị thay đổi: {name.name}.")
    profile = Path(worker["profile"])
    if require_profile and read_json(directory / "config.json").get("guest_profile"):
        expected = guest_profiles(root) / f"chrome_profile_worker_{worker['id']:02}"
        if profile != expected or profile.resolve() != expected:
            raise ValueError("Đường dẫn profile khách không hợp lệ.")
        profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    elif require_profile and (profile.is_symlink() or not (profile / ".activated").is_file()):
        raise ValueError(f"Profile của worker {worker['id']} chưa kích hoạt hoặc không còn đúng đường dẫn.")
    return directory, profile


def direct_assignments(root, worker, config):
    assignments = read_json(root / worker["assignments"])
    names = [entry["output_name"] for entry in assignments]
    merged = root / "merged"
    if (merged.is_symlink() or config["output_dir"] != str(merged)
            or len(names) != worker["count"] or names != config.get("vendor_output_names")
            or len({n.casefold() for n in names}) != len(names)):
        raise ValueError("Đường dẫn merged không khớp phân công đã chốt.")
    return assignments


def _is_matching_worker_process(pid: int | None, root: Path, worker_id: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        cmdline = psutil.Process(pid).cmdline()
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
        return False
    norm_root = os.path.normcase(os.path.abspath(str(root)))
    has_root = any(os.path.normcase(os.path.abspath(arg)) == norm_root for arg in cmdline) or str(root) in cmdline
    return has_root and "--_worker" in cmdline and str(worker_id) in cmdline


def close_orphan_browser(profile, port):
    """Only close an orphaned Chromium that owns this worker's exact profile and CDP port."""
    norm_profile = os.path.normcase(os.path.abspath(str(profile)))
    port_arg = f"--remote-debugging-port={port}"
    for proc in psutil.process_iter(["pid", "ppid", "name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if "chrome" not in name and "chromium" not in name:
                continue
            cmdline = proc.info.get("cmdline") or []
            if port_arg not in cmdline:
                continue
            has_profile = any(
                arg.startswith("--user-data-dir=")
                and os.path.normcase(os.path.abspath(arg.split("=", 1)[1])) == norm_profile
                for arg in cmdline
            )
            if not has_profile:
                continue
            ppid = proc.info.get("ppid") or 0
            parent_alive = ppid > 1 and psutil.pid_exists(ppid) and ppid != os.getpid()
            if parent_alive:
                raise ValueError(f"CDP {port} / profile vẫn do một tiến trình khác sử dụng.")
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except psutil.TimeoutExpired:
                proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue


def worker_main(root, worker_id, supervisor_pid, acknowledge_review):
    if os.name == "posix":
        # Linux delivers SIGINT even if the supervisor is killed. Check the fork/exec race too.
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGINT, 0, 0, 0) or os.getppid() != supervisor_pid:
            return 75
    else:
        if not psutil.pid_exists(supervisor_pid):
            return 75
        if hasattr(signal, "SIGBREAK"):
            def _handle_break(signum, frame):
                raise KeyboardInterrupt()
            signal.signal(signal.SIGBREAK, _handle_break)
    import durable_crawler as durable

    manifest = read_json(root / "manifest.json")
    worker = manifest["workers"][worker_id - 1]
    directory, profile = verify_worker(root, worker)
    config = read_json(directory / "config.json")
    if manifest.get("storage") == DIRECT_STORAGE:
        direct_assignments(root, worker, config)
    port = worker["cdp_port"]
    uid_suffix = os.getuid() if hasattr(os, "getuid") else "win"
    port_locks = Path(tempfile.gettempdir()) / f"crawl-ai-cdp-{uid_suffix}"
    port_locks.mkdir(exist_ok=True)
    worker_count = len(manifest["workers"])
    spacing = config["delay_between_vendors_sec"] if worker_count > 1 else 0.0
    maps_slots = min(2, worker_count)
    # A zero local delay must not let the two-slot batch fire navigations in a burst.
    spacing = max(1.0 if maps_slots == 2 else 0.0, spacing)
    image_spacing = max(config["delay_between_images_sec"], config.get("durable_min_delay_between_images_sec", 1.0))
    traffic = Traffic(root, worker_id, spacing, durable.OUTAGE_DELAYS[0], maps_slots=maps_slots,
                      image_spacing=image_spacing if worker_count > 1 else 0.0)
    args = SimpleNamespace(profile_dir=str(profile), cdp_port=port, from_index=1, through=worker["count"],
                           single_pass=False, resume_after_review=acknowledge_review)
    token = current_traffic.set(traffic)
    try:
        with profile_lock(profile), exclusive_lock(port_locks / f"{port}.lock"), exclusive_lock(directory / "worker.lock"):
            close_orphan_browser(profile, port)
            logger = durable.batch.CrawlLogger(config["log_file"], overwrite=False)
            ledger = durable.Ledger(directory / STATE_NAME, config, worker["count"], [], logger)
            traffic.activity("idle")
            return asyncio.run(durable.run(ledger, config, logger, args))
    except BlockingIOError as exc:
        print(f"Worker {worker_id}: profile, CDP hoặc checkpoint đang được sử dụng: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"Worker {worker_id}: {exc}", file=sys.stderr)
        traceback.print_exc()
        return 75
    finally:
        current_traffic.reset(token)


def progress(root, manifest):
    workers, totals = [], Counter()
    for worker in manifest["workers"]:
        directory = worker_dir(root, worker["id"])
        state = read_if_present(directory / STATE_NAME, {"rows": []})
        rows = state["rows"]
        count = Counter(row["status"] for row in rows)
        count["pending"] += worker["count"] - len(rows)
        metrics = read_if_present(directory / "metrics.json", {})
        activity = read_if_present(directory / "activity.json", {})
        review = read_if_present(worker_review_path(root, worker["id"]), None)
        record = {
            "id": worker["id"], "assigned": worker["count"], "status": worker["status"],
            **{key: count[key] for key in ("done", "empty", "pending", "retry", "manual")},
            "finished": count["done"] + count["empty"],
            "unfinished": worker["count"] - count["done"] - count["empty"],
            "quick_retry": sum(r["status"] in ("pending", "retry") and r["attempts"] > 0
                               and r["eligible_at"] > time.time() for r in rows),
            "makeup_waiting": sum(r["status"] == "retry" and not r["attempts"] for r in rows),
            "retry_limit_done": sum(r["status"] == "done" and r.get("retry_limit_reached") is True for r in rows),
            "retry_limit_empty": sum(r["status"] == "empty" and r.get("retry_limit_reached") is True for r in rows),
            "http_429": metrics.get("http_429", 0), "http_503": metrics.get("http_503", 0),
            "captcha": metrics.get("captcha", 0), "image_attempts": metrics.get("image", 0),
            "image_responses_ok": metrics.get("image_ok", 0), "maps_attempts": metrics.get("maps", 0),
            "review": review, "retry_not_before": float(max(state.get("blocked_until", 0), (review or {}).get("until", 0))),
            "elapsed_seconds": round(worker.get("elapsed", 0) + (
                max(0, time.time() - worker["launched"]) if worker["status"] == "running" else 0
            )),
        }
        if worker["status"] == "running":
            if not _is_matching_worker_process(worker.get("pid"), root, worker["id"]):
                record["status"] = "interrupted"
        active = record["status"] == "running" and activity.get("phase") == "active"
        record["active"] = int(active)
        if active and activity.get("vendor"):
            vendor = dict(activity["vendor"])
            assignments = read_json(root / worker["assignments"])
            vendor["source_index"] = assignments[vendor["index"] - 1]["source_index"]
            record["current_vendor"] = vendor
        totals.update({key: value for key, value in record.items() if type(value) is int and key not in
                       ("id", "elapsed_seconds")})
        workers.append(record)
    return {
        "batch_id": manifest["batch_id"],
        "storage": manifest.get("storage", "worker_output"),
        "status": ("interrupted" if manifest["status"] == "running" and any(
            worker["status"] == "interrupted" for worker in workers
        ) and not any(worker["status"] == "running" for worker in workers) else manifest["status"]),
        "source_vendors": manifest["total"],
        "duplicates": len(manifest["duplicates"]), "elapsed_seconds": round(time.time() - manifest["started_at"]),
        "traffic": read_json(root / "traffic.json"), "totals": dict(totals),
        "workers": workers, "merge": manifest["merge"],
    }


def vendor_files(directory, vendor, *, validate_urls=False):
    from crawl_images import _indexed_image_exists

    summary = directory / "vendor_info.json"
    contents = list(directory.rglob("*"))
    if any(item.is_symlink() for item in contents):
        raise ValueError(f"Không xác minh thư mục có đường dẫn liên kết: {directory}.")
    data = read_json(summary) if summary.is_file() else {}
    if not isinstance(data, dict) or str(data.get("stt")) != str(vendor["stt"]) or data.get("target_url") != vendor["url"]:
        raise ValueError(f"vendor_info.json không khớp STT {vendor['stt']}: {directory}")
    files = [summary.relative_to(directory)]
    for group in ("menu", "general"):
        group_dir = directory / group
        index = group_dir / f"{group}_images_info.json"
        entries = read_json(index) if index.is_file() else []
        if not isinstance(entries, list):
            raise ValueError(f"Chỉ mục ảnh không hợp lệ: {index}.")
        seen, urls = set(), set()
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("file_name"), str):
                raise ValueError(f"Tên ảnh trong chỉ mục không hợp lệ: {index}.")
            name = entry["file_name"]
            url = entry.get("url")
            if validate_urls and (not isinstance(url, str) or not url or url in urls):
                raise ValueError(f"URL ảnh hoặc chỉ mục không hợp lệ: {directory.name}/{group}/{name}.")
            if name in seen or not _indexed_image_exists(entry, str(group_dir)):
                raise ValueError(f"Ảnh hoặc chỉ mục không hợp lệ: {directory.name}/{group}/{name}.")
            seen.add(name)
            if validate_urls:
                urls.add(url)
            files.append((group_dir / name).relative_to(directory))
        if index.is_file():
            files.append(index.relative_to(directory))
        if data.get(f"total_{group}_images", 0) != len(seen):
            raise ValueError(f"Số ảnh {group} không khớp vendor_info.json: {directory}.")
    indexed = set(files)
    for item in contents:
        if item.is_file() and item.relative_to(directory) not in indexed and not (
            item.name.startswith(".crawl-ai-") and item.suffix == ".tmp"
        ):
            raise ValueError(f"Tệp chưa nằm trong chỉ mục: {item}.")
    return files


def completed_assignments(root, manifest):
    for worker in manifest["workers"]:
        directory, _ = verify_worker(root, worker, require_profile=False)
        state = read_json(directory / STATE_NAME)
        if manifest.get("storage") == DIRECT_STORAGE:
            assignments = direct_assignments(root, worker, read_json(directory / "config.json"))
        else:
            assignments = read_json(root / worker["assignments"])
        if len(state["rows"]) != len(assignments):
            raise ValueError(f"Checkpoint worker {worker['id']} không khớp phân công.")
        for row, assignment in zip(state["rows"], assignments):
            vendor = assignment["vendor"]
            if row["index"] != assignment["local_index"] or row["vendor"] != vendor:
                raise ValueError(f"Định danh checkpoint worker {worker['id']} không khớp phân công.")
            if row["status"] not in ("done", "empty"):
                raise ValueError(f"STT {vendor['stt']} chưa chốt, không hợp nhất.")
            yield directory, row, assignment


def verify_direct_output(root, manifest):
    merged = root / "merged"
    assigned_names = set()
    files = {}
    folders = 0
    for _, row, assignment in completed_assignments(root, manifest):
        name = assignment["output_name"]
        if name in assigned_names:
            raise ValueError(f"Trùng thư mục đã phân công trong merged: {name}.")
        assigned_names.add(name)
        output = merged / name
        if output.is_symlink() or (output.exists() and not output.is_dir()):
            raise ValueError(f"Thư mục ảnh không hợp lệ: {output}.")
        if row["status"] == "empty":
            if not output.exists() or all(
                child.name in ("menu", "general") and child.is_dir()
                and not child.is_symlink() and not any(child.iterdir()) for child in output.iterdir()
            ):
                continue
        paths = vendor_files(output, row["vendor"], validate_urls=True)
        if row["status"] == "empty" and any(path.suffix != ".json" for path in paths):
            raise ValueError(f"Vendor {row['vendor']['stt']} đã chốt 0 ảnh nhưng có ảnh.")
        folders += int(row["status"] == "done")
        for path in paths:
            file = output / path
            files[file.relative_to(merged).as_posix()] = {"size": file.stat().st_size, "sha256": digest(file)}
    if len(assigned_names) != manifest["total"]:
        raise ValueError("Số thư mục đã phân công không khớp manifest.")
    merged.mkdir(exist_ok=True)
    if any(path.name not in assigned_names or path.is_symlink() for path in merged.iterdir()):
        raise ValueError("Có thư mục hoặc tệp chưa được phân công trong merged.")

    index = root / "merged-checksums.json"
    previous = manifest["merge"].get("checksums_sha256")
    if previous:
        if index.is_symlink() or digest(index) != previous or read_json(index) != files:
            raise ValueError("Nội dung merged khác kết quả đã xác minh.")
    else:
        atomic_json(index, files)
    manifest["merge"] = {"status": "verified", "folders": folders, "files_before": len(files),
                         "files_after": len(files), "path": str(merged), "checksums_sha256": digest(index)}
    manifest["status"] = "complete"
    atomic_json(root / "manifest.json", manifest)


def merge_output(root, manifest):
    if manifest.get("storage") == DIRECT_STORAGE:
        try:
            verify_direct_output(root, manifest)
        except (OSError, ValueError, TypeError, KeyError):
            if manifest["status"] == "complete":
                manifest["status"] = "verification_failed"
                manifest["merge"]["status"] = "failed"
                atomic_json(root / "manifest.json", manifest)
            raise
        return
    merged = root / "merged"
    destinations, files_before = [], 0
    names = set()
    for directory, row, assignment in completed_assignments(root, manifest):
        vendor = row["vendor"]
        base = directory / "output" / str(row["index"])
        folders = list(base.iterdir()) if base.exists() else []
        if not folders and row["status"] == "empty":
            continue
        if len(folders) != 1 or not folders[0].is_dir() or folders[0].is_symlink():
            raise ValueError(f"Thư mục ảnh không đúng cấu trúc: {base}.")
        source = folders[0]
        paths = vendor_files(source, vendor)
        if row["status"] == "empty":
            if any(path.suffix != ".json" for path in paths):
                raise ValueError(f"Vendor {vendor['stt']} đã chốt 0 ảnh nhưng có ảnh.")
            continue
        name = source.name
        if name.casefold() in names:
            suffix = re.sub(r"[^\w.-]+", "_", str(vendor["stt"]))
            name = f"{source.name}_{suffix}"
            counter = assignment["source_index"]
            while name.casefold() in names:
                name = f"{source.name}_{suffix}_{counter}"
                counter += 1
        names.add(name.casefold())
        destinations.append((source, name, paths))
        files_before += len(paths)
    expected = {Path(name) / path: source / path for source, name, paths in destinations for path in paths}
    for source, name, _ in destinations:
        # Keep empty menu/general directories when the original output has them.
        for group in ("menu", "general"):
            if (source / group).is_dir():
                expected[Path(name) / group] = None

    def validate(target):
        actual = {p.relative_to(target) for p in target.rglob("*") if p.is_file()}
        if actual != {path for path, source in expected.items() if source}:
            raise ValueError("Số lượng hoặc tên tệp sau hợp nhất không khớp.")
        for relative, source in expected.items():
            path = target / relative
            if path.is_symlink() or (source and digest(path) != digest(source)) or (not source and not path.is_dir()):
                raise ValueError(f"Kết quả hợp nhất không khớp: {relative}.")
        return len(actual)

    if merged.is_symlink():
        raise ValueError("Đường dẫn merged không được là liên kết.")
    if merged.exists():
        count = validate(merged)
    else:
        with TemporaryDirectory(prefix=".merge-", dir=root) as temporary:
            staging = Path(temporary) / "merged"
            staging.mkdir()
            for relative, source in expected.items():
                target = staging / relative
                if source:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
                    with target.open("r+b") as handle:
                        os.fsync(handle.fileno())
                else:
                    target.mkdir(parents=True, exist_ok=True)
            count = validate(staging)
            for directory, _, _ in os.walk(staging, topdown=False):
                sync_directory(directory)
            os.replace(staging, merged)
            sync_directory(root)
    manifest["merge"] = {"status": "verified", "folders": len(destinations), "files_before": files_before,
                         "files_after": count, "path": str(merged)}
    manifest["status"] = "complete"
    atomic_json(root / "manifest.json", manifest)


_TERMINAL_NOISE_RE = re.compile(
    r"^(?:"
    r"={20,}|"
    r"\s*Crawl4AI Cloud is live:.*|"
    r"\s*1,000 free credits every month.*|"
    r"\s*Get a key in 10 seconds:.*|"
    r"\s*The library stays open source.*|"
    r"SUCCESS: The process with PID \d+.*|"
    r"ERROR: The process with PID \d+.*|"
    r"Reason: There is no running instance of the task\.?"
    r")$"
)
_DURABLE_LINE_RE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\] \[DURABLE\] (.+)$")


def _format_worker_terminal_line(number, raw_line):
    line = raw_line.rstrip("\r\n")
    if not line.strip() or _TERMINAL_NOISE_RE.match(line):
        return None
    matched = _DURABLE_LINE_RE.match(line)
    if not matched:
        return f"[W{number}] {line}"
    ts, body = matched.groups()
    if (
        body.startswith("Tải tuần tự, nghỉ ")
        or body.startswith("Giới hạn ")
        or body.startswith("Đã xóa thư mục 0 ảnh của vendor ")
        or (body.startswith("{") and body.endswith("}"))
    ):
        return None
    if m := re.match(r"^Vendor (.+?) (\d+/\d+), lượt (\d+)\.$", body):
        stt, pos, attempt = m.groups()
        return f"[W{number} {ts}] ▶ Vendor {stt} ({pos}) | Lượt {attempt}"
    if m := re.match(r"^Vendor (.+?) hoàn tất \(Menu \+(\d+), General \+(\d+), 0 ảnh=(True|False)\)\.$", body):
        stt, menu, general, empty = m.groups()
        if empty == "True":
            return f"[W{number} {ts}] ○ Vendor {stt} xong | 0 ảnh (bỏ qua)"
        return f"[W{number} {ts}] ✓ Vendor {stt} xong | Menu +{menu}, General +{general}"
    if m := re.match(r"^Vendor (.+?) đã xử lý \((.+?)\) sau (\d+) lượt thử\.$", body):
        stt, result, tries = m.groups()
        return f"[W{number} {ts}] ⚠ Vendor {stt} | {result} sau {tries} lượt"
    if m := re.match(r"^Chờ ([\d.]+s) trước vendor (.+?)\.$", body):
        delay, stt = m.groups()
        return f"[W{number} {ts}] ⏳ Chờ {delay} (vendor {stt})"
    if body.startswith("Đã nhận yêu cầu dừng."):
        return f"[W{number} {ts}] ■ Đã nhận lệnh dừng, đã lưu tiến độ."
    if m := re.match(r"^Vendor (.+?) cần xác minh: (.+)\.$", body):
        stt, reason = m.groups()
        return f"[W{number} {ts}] ! Vendor {stt} cần xác minh: {reason}"
    return f"[W{number} {ts}] {body}"


def migrate_worker_reviews(root, traffic):
    legacy = traffic.pop("worker_reviews", {})
    shared = traffic["review"]
    if shared and is_verification_challenge(shared["reason"]):
        legacy.setdefault(str(shared["worker"]), shared)
        traffic["review"] = None
    for key, review in legacy.items():
        path = worker_review_path(root, int(key))
        if traffic.get("worker") == int(key) and traffic.get("reason") == review["reason"]:
            review = {**review, "until": max(review.get("until", 0), traffic["until"])}
            traffic.update(until=0, recovery=False, reason=None, worker=None)
        if not path.exists():
            atomic_json(path, review)


def review_resume_request(root, worker_id):
    path = worker_review_path(root, worker_id)
    try:
        return path.with_name(f"resume-{digest(path)}.json")
    except FileNotFoundError:
        return None


def acquire_supervisor(root, stack, args):
    lock_path = root / "supervisor.lock"
    try:
        return stack.enter_context(exclusive_lock(lock_path))
    except BlockingIOError:
        if not (args.resume and args.worker_id and args.acknowledge_review):
            raise

    manifest = read_json(root / "manifest.json")
    if manifest["version"] != VERSION or args.worker_id > len(manifest["workers"]):
        raise ValueError("Worker không thuộc phiên đã chốt.")
    worker = manifest["workers"][args.worker_id - 1]
    request = review_resume_request(root, args.worker_id)
    if not request:
        raise ValueError(f"Worker {args.worker_id} không có CAPTCHA đang chờ xác minh.")
    _, profile = verify_worker(root, worker)
    with profile_lock(profile):
        if review_resume_request(root, args.worker_id) != request:
            raise ValueError(f"Yêu cầu xác minh của worker {args.worker_id} đã thay đổi.")
        atomic_json(request, {"requested_at": time.time()})

    # The existing supervisor normally starts the worker. If it exits at the
    # same time this command arrives, take over the still-pending request here.
    deadline = time.monotonic() + 5
    while request.exists() and time.monotonic() < deadline:
        try:
            lock = stack.enter_context(exclusive_lock(lock_path))
        except BlockingIOError:
            time.sleep(0.1)
            continue
        if request.exists():
            if review_resume_request(root, args.worker_id) != request:
                request.unlink(missing_ok=True)
                raise ValueError(f"Yêu cầu xác minh của worker {args.worker_id} đã thay đổi.")
            return lock
        break
    print(f"Đã gửi yêu cầu tiếp tục riêng worker {args.worker_id}. Dùng --status để theo dõi.", flush=True)
    return None


def supervise(root, manifest, selected, lock, acknowledge_review):
    from durable_crawler import RESTART_DELAY

    manifest_path = root / "manifest.json"
    if not selected or any(i < 1 or i > len(manifest["workers"]) for i in selected):
        raise ValueError("Worker không thuộc phiên đã chốt.")
    if manifest["status"] == "complete":
        merge_output(root, manifest)
        return 0
    stop_path = root / "stop.json"
    control = Traffic(root, min(selected), 0, 0)
    review_workers = {w["id"] for w in manifest["workers"] if read_if_present(
        worker_dir(root, w["id"]) / STATE_NAME, {}
    ).get("review")}
    with control.transaction() as traffic:
        migrate_worker_reviews(root, traffic)
        review_workers.update(w["id"] for w in manifest["workers"] if worker_review_path(root, w["id"]).is_file())
        shared_review = traffic["review"]
        if shared_review:
            number = shared_review["worker"]
            if not acknowledge_review or number not in selected:
                raise ValueError(f"Xác minh thủ công và chọn worker {number} để tiếp tục.")
            review_workers.add(number)
            traffic["review"] = None
        acknowledged = review_workers & selected if acknowledge_review else set()
    review_workers -= acknowledged
    stop_path.unlink(missing_ok=True)
    active, restart_at, failures = {}, {}, Counter()
    log_paths, log_offsets, log_remainders, last_printed = {}, {}, {}, {}
    last_reported_finished = -1
    signalled = {}
    stopping = False

    def _print_overall_progress():
        nonlocal last_reported_finished
        try:
            totals = progress(root, manifest)["totals"]
        except OSError:
            return
        finished = totals["finished"]
        assigned = totals["assigned"]
        if finished == last_reported_finished:
            return
        last_reported_finished = finished
        pct = int((finished * 100) / assigned) if assigned else 100
        print(
            f"[Tiến độ] {finished}/{assigned} ({pct}%) | Thành công: {totals['done']} | "
            f"Rỗng: {totals['empty']} | Còn lại: {totals['unfinished']}",
            flush=True,
        )

    def _emit_worker_line(number, raw_line):
        formatted = _format_worker_terminal_line(number, raw_line)
        if not formatted or last_printed.get(number) == formatted:
            return
        last_printed[number] = formatted
        print(formatted, flush=True)
        if any(marker in formatted for marker in ("✓ Vendor ", "○ Vendor ", "⚠ Vendor ")):
            _print_overall_progress()

    def _drain_worker_logs(number, *, flush_partial=False):
        path = log_paths.get(number)
        if not path or not path.is_file():
            return
        try:
            with path.open("rb") as handle:
                handle.seek(log_offsets.get(number, 0))
                chunk = handle.read()
                log_offsets[number] = handle.tell()
        except OSError:
            return
        if chunk:
            text = log_remainders.get(number, "") + chunk.decode("utf-8", errors="replace")
            lines = text.splitlines(keepends=True)
            rem = ""
            if lines and not lines[-1].endswith(("\n", "\r")):
                rem = lines.pop()
            log_remainders[number] = rem
            for raw in lines:
                _emit_worker_line(number, raw)
        if flush_partial and log_remainders.get(number):
            _emit_worker_line(number, log_remainders.pop(number))

    def request_stop(signum, frame):
        nonlocal stopping
        stopping = True

    old_handlers = {sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM) if hasattr(signal, sig.name)}
    manifest["status"] = "running"
    workers = {w["id"]: w for w in manifest["workers"]}
    waiting = set()
    last_finished = {}
    for number, worker in workers.items():
        state = read_if_present(worker_dir(root, number) / STATE_NAME, {"rows": []})
        last_finished[number] = sum(row["status"] in ("done", "empty") for row in state["rows"])
        complete = len(state["rows"]) == last_finished[number] == worker["count"]
        status = "review" if number in review_workers else "paused"
        worker.update(status="complete" if complete else status, pid=None)
        if number in selected and not complete and number not in review_workers:
            waiting.add(number)

    def save():
        atomic_json(manifest_path, manifest)

    save()
    print(
        f"=== Multi-Worker ({manifest['batch_id']}) | {len(selected)} worker | "
        f"Từ index {manifest.get('from_index', 1)} | Tổng {manifest['total']} quán ===",
        flush=True,
    )
    _print_overall_progress()
    try:
        while active or waiting:
            new_review = read_json(root / "traffic.json")["review"]
            review_worker = new_review["worker"] if new_review else None
            stopping = stopping or stop_path.exists()
            if stopping or new_review:
                waiting.clear()
                for number, child in active.items():
                    if child.poll() is not None or (not stopping and number == review_worker):
                        continue
                    if number not in signalled:
                        child.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
                        signalled[number] = time.monotonic()
                    elif time.monotonic() - signalled[number] > 35:
                        child.kill()
            else:
                for number, worker in workers.items():
                    if worker["status"] == "review" and number not in active:
                        request = review_resume_request(root, number)
                        if request and request.is_file():
                            acknowledged.add(number)
                            waiting.add(number)
                            failures.pop(number, None)
                            restart_at.pop(number, None)
            for number in sorted(waiting):
                if time.monotonic() < restart_at.get(number, 0):
                    continue
                worker = workers[number]
                directory = worker_dir(root, number)
                command = [sys.executable, "-u", __file__, "--run-dir", str(root), "--_worker",
                           str(number), "--_parent", str(os.getpid())]
                request = None
                if number in acknowledged:
                    command.append("--acknowledge-review")
                    request = review_resume_request(root, number)
                env = {
                    **os.environ,
                    "CRAWL4_AI_BASE_DIRECTORY": str(cache_directory(root, f"workers/worker_{number:02}/cache")),
                    "CRAWL4AI_NO_CLOUD_NOTICE": "1",
                    "PYTHONUTF8": "1",
                    "PYTHONIOENCODING": "utf-8",
                }
                popen_kwargs = {
                    "cwd": REPO,
                    "stdin": subprocess.DEVNULL,
                    "stderr": subprocess.STDOUT,
                    "env": env,
                }
                if os.name == "nt":
                    popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
                else:
                    popen_kwargs["start_new_session"] = True
                    popen_kwargs["pass_fds"] = (lock.fileno(),)
                log_path = directory / "logs" / "terminal.log"
                log_paths[number] = log_path
                try:
                    with retry_file_io(log_path.open, "a", encoding="utf-8") as log:
                        log_offsets[number] = retry_file_io(os.fstat, log.fileno()).st_size
                        child = subprocess.Popen(command, stdout=log, **popen_kwargs)
                except OSError as exc:
                    if not is_transient_io(exc):
                        raise
                    traceback.print_exc()
                    failures[number] += 1
                    if failures[number] <= 2:
                        restart_at[number] = time.monotonic() + RESTART_DELAY
                        worker["status"] = "restarting"
                    else:
                        waiting.remove(number)
                        worker["status"] = "failed"
                        worker["exit_code"] = 75
                    save()
                    continue
                log_remainders[number] = ""
                print(f"Worker {number:02} PID {child.pid}", flush=True)
                active[number] = child
                waiting.remove(number)
                worker.update(status="running", pid=child.pid, launched=time.time())
                save()
                if request:
                    request.unlink(missing_ok=True)
                break
            for number, child in list(active.items()):
                _drain_worker_logs(number)
                code = child.poll()
                if code is None:
                    continue
                _drain_worker_logs(number, flush_partial=True)
                worker = workers[number]
                worker["elapsed"] = worker.get("elapsed", 0) + time.time() - worker["launched"]
                worker.update(pid=None, exit_code=code)
                try:
                    state = read_if_present(worker_dir(root, number) / STATE_NAME, {"rows": []})
                except OSError as exc:
                    if not is_transient_io(exc):
                        raise
                    traceback.print_exc()
                    state = {"rows": []}
                    code = worker["exit_code"] = 75
                finished = sum(row["status"] in ("done", "empty") for row in state["rows"])
                if finished > last_finished[number]:
                    last_finished[number] = finished
                    failures.pop(number, None)
                completed = len(state["rows"]) == finished == worker["count"]
                if completed:
                    worker["status"] = "complete"
                elif state.get("review") or number == review_worker or worker_review_path(root, number).is_file():
                    worker["status"] = "review"
                elif stopping or new_review:
                    worker["status"] = "paused"
                elif code in (75, -9, -11, -15) and failures[number] < 2:
                    failures[number] += 1
                    worker["status"] = "restarting"
                    restart_at[number] = time.monotonic() + RESTART_DELAY
                    waiting.add(number)
                else:
                    worker["status"] = "failed"
                del active[number]
                save()
            if active or waiting:
                time.sleep(0.25)
    finally:
        if active:
            for number, child in active.items():
                if child.poll() is None and number not in signalled:
                    child.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
            for child in active.values():
                try:
                    child.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    child.terminate()
            for number in list(active):
                _drain_worker_logs(number, flush_partial=True)
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
    has_review = read_json(root / "traffic.json")["review"] or any(w["status"] == "review" for w in workers.values())
    manifest["status"] = "review" if has_review else "paused"
    save()
    if all(worker["status"] == "complete" for worker in workers.values()):
        merge_output(root, manifest)
        return 0
    return 2 if not stopping and not stop_path.exists() else 130


def _resolve_default_run_dir(config_path: Path) -> Path:
    default_dir = Path("data/multi_worker/active")
    if config_path.is_file():
        try:
            cfg = read_json(config_path)
            if isinstance(cfg, dict) and cfg.get("multi_worker_run_dir"):
                default_dir = Path(cfg["multi_worker_run_dir"])
        except Exception:
            pass
    return default_dir if default_dir.is_absolute() else (REPO / default_dir)


def cli(args):
    root = (args.run_dir or _resolve_default_run_dir(args.config)).resolve()
    # Keep the opt-in session physically separate from the legacy crawler's output and checkpoints.
    protected = (REPO, REPO / "output", REPO / "data" / "progress", REPO / "chrome_profile")
    if any(root == path or (path != REPO and root.is_relative_to(path)) for path in protected):
        raise ValueError("--run-dir cần một thư mục phiên riêng.")
    manifest_path = root / "manifest.json"
    if args._worker is not None:
        try:
            return worker_main(root, args._worker, args._parent, args.acknowledge_review)
        except OSError:
            traceback.print_exc()
            return 75
    if args.status or args.stop:
        manifest = read_json(manifest_path)
        if args.stop:
            atomic_json(root / "stop.json", {"requested_at": time.time()})
            return 0
        print(json.dumps(progress(root, manifest), ensure_ascii=False, indent=2))
        return 0
    if not manifest_path.exists() and not args.workers:
        raise ValueError("Chưa có phiên này. Dùng --workers để tạo phiên mới.")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.environ["CRAWL4_AI_BASE_DIRECTORY"] = str(cache_directory(root, "supervisor_cache"))
    with ExitStack() as stack:
        lock = acquire_supervisor(root, stack, args)
        if lock is None:
            return 0
        if args.workers:
            if manifest_path.exists():
                raise ValueError("Phiên đã tồn tại. Dùng --resume và giữ nguyên phân công.")
            manifest = prepare(root, args)
        else:
            manifest = read_json(manifest_path)
        if manifest["version"] != VERSION:
            raise ValueError("Phiên bản manifest không được hỗ trợ.")
        if args.merge:
            merge_output(root, manifest)
            return 0
        if args.request_interval:
            with Traffic(root, 1, 0, 0).transaction() as state:
                state["request_interval_sec"] = args.request_interval
        selected = {args.worker_id} if args.worker_id else {w["id"] for w in manifest["workers"]}
        return supervise(root, manifest, selected, lock, args.acknowledge_review)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--workers", type=int, choices=(1, 2, 3))
    for name in ("resume", "stop", "status", "merge"):
        modes.add_argument(f"--{name}", action="store_true")
    modes.add_argument("--_worker", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--_parent", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--run-dir", type=Path, default=None, help="Thư mục phiên chạy (mặc định đọc từ multi_worker_run_dir trong config).")
    parser.add_argument("--input", type=lambda value: Path(value).resolve())
    parser.add_argument("--config", type=lambda value: Path(value).resolve(), default=REPO / "config/crawler_config.json")
    parser.add_argument("--profiles-dir", type=Path)
    parser.add_argument("--guest", action="store_true", help="Khởi tạo lô với profile khách riêng trên máy chạy.")
    parser.add_argument("--limit", type=int, help="Giới hạn số bản ghi từ vị trí bắt đầu (tính cả bản ghi invalid).")
    parser.add_argument("--from-index", type=int, default=None, help="Vị trí bắt đầu theo thứ tự trong JSON nguồn (từ 1, chỉ dùng với --workers).")
    parser.add_argument("--worker-id", type=int, choices=(1, 2, 3))
    parser.add_argument("--acknowledge-review", action="store_true")
    parser.add_argument("--request-interval", nargs=2, type=float, metavar=("MIN", "MAX"),
                        help="Khoảng cách ngẫu nhiên trong lô, tính riêng giữa các lượt Maps và giữa các lượt tải ảnh (giây).")
    args = parser.parse_args()
    if args.guest and (not args.workers or args.profiles_dir is not None):
        parser.error("--guest chỉ dùng cho lô mới và không dùng cùng --profiles-dir.")
    if args.request_interval:
        low, high = args.request_interval
        if not ((args.workers or args.resume) and not args.worker_id):
            parser.error("--request-interval chỉ dùng khi khởi tạo hoặc resume toàn lô.")
        if not (0 <= low <= high and math.isfinite(high)):
            parser.error("--request-interval cần hai số hữu hạn với 0 <= MIN <= MAX.")
    if (args.limit is not None and args.limit < 1) or (args.worker_id and not args.resume):
        parser.error("--limit phải dương. --worker-id chỉ dùng với --resume.")
    if args.from_index is not None and (args.from_index < 1 or not args.workers):
        parser.error("--from-index phải >= 1 và chỉ dùng khi khởi tạo phiên mới với --workers.")
    if args.acknowledge_review and not (args.resume or args._worker):
        parser.error("--acknowledge-review chỉ dùng khi khôi phục sau xác minh.")
    try:
        return cli(args)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Multi-worker: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
