"""Opt-in end-to-end benchmark with real Chromium, fake pages and loopback images."""

from collections import Counter
from contextlib import contextmanager
from hashlib import file_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time

from PIL import Image
import psutil


REPO = Path(__file__).resolve().parents[1]
PICTURE_HOST = "https://lh3.googleusercontent.com/grass-cs/"


def photo(name):
    return f'<img width="120" height="100" src="{PICTURE_HOST}{name}=w120-h100">'


class Fixture(BaseHTTPRequestHandler):
    request_count = {}
    picture_requests = Counter()
    fail_once = set()
    navigation_delay = 0
    navigation_windows = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/picture/"):
            name = self.path.rsplit("/", 1)[-1].partition("=")[0]
            self.picture_requests[name] += 1
            if name in self.fail_once and self.picture_requests[name] == 1:
                self.send_response(503)
                self.send_header("Retry-After", "1")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            time.sleep(0.22)
            with BytesIO() as stream:
                Image.new("RGB", (128, 100), (10, 20, 30)).save(stream, format="JPEG")
                body = stream.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
        elif self.path.startswith("/google.com/maps/place/"):
            number = int(self.path.rsplit("/", 1)[-1])
            if self.navigation_delay:
                started = time.monotonic()
                time.sleep(self.navigation_delay)
                self.navigation_windows.append((number, started, time.monotonic()))
            self.request_count[number] = self.request_count.get(number, 0) + 1
            title = f"Pilot {number}"
            images = "".join(photo(f"pilot-{number}-general-{i}") for i in range(number % 3 + 1))
            menu = "".join(photo(f"pilot-{number}-menu-{i}") for i in range(2))
            body = f'''
                <meta charset="utf-8">
                <meta http-equiv="Content-Security-Policy" content="img-src 'none'">
                <main role="main" aria-label="{title}">
                    <h1>{title}</h1>
                    <div role="tablist">
                        <button role="tab" aria-label="Overview of {title}" aria-selected="false"
                            onclick="document.querySelector('#hero').hidden=false; document.querySelector('#menu').hidden=true">
                            Overview
                        </button>
                        <button role="tab" aria-selected="true">Menu</button>
                    </div>
                    <button id="hero" hidden aria-label="Photo of {title}"
                        onclick="document.querySelector('#album').hidden=false">See photos</button>
                    <div id="menu"><h2>Menu</h2><div class="cRLbXd"
                      style="width:100px;height:115px;white-space:nowrap;overflow-x:auto">{menu}</div><h2>Highlights</h2></div>
                </main>
                <div id="album" role="dialog" aria-label="Photos of {title}" hidden>
                    <div role="feed" style="height:150px; width:400px; overflow-y:auto">
                        {images}<div style="height:2000px"></div>
                    </div>
                </div>
            '''.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
        else:
            self.send_error(404)
            return
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


@contextmanager
def server():
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as http:
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}"
        finally:
            http.shutdown()
            thread.join()


def pilot_environment(directory, address, recovery=False):
    # Redirect only the fixture image URLs. No requests to Maps/Google images are needed.
    (directory / "sitecustomize.py").write_text(f"""
import httpx
from urllib.parse import urlsplit
original_get = httpx.AsyncClient.get
async def local_get(self, url, *args, **kwargs):
    remote = urlsplit(str(url))
    if remote.hostname == 'lh3.googleusercontent.com' and remote.path.startswith('/grass-cs/pilot-'):
        url = {address!r} + '/picture/' + remote.path.split('/')[-1]
    return await original_get(self, url, *args, **kwargs)
httpx.AsyncClient.get = local_get
""")
    if recovery:
        with (directory / "sitecustomize.py").open("a") as hook:
            hook.write(f"""
import os
import signal
import sys
from pathlib import Path
if Path(sys.argv[0]).name == 'multi_worker.py':
    import durable_crawler
    durable_crawler.OUTAGE_DELAYS = (1, 2, 4, 8)
    durable_crawler.RESTART_DELAY = 1
    if '--_worker' in sys.argv:
        import crawl_images
        save_image = crawl_images._save_image
        marker = Path({str(directory / 'worker-crash.json')!r})
        def crash_after_save(path, data):
            save_image(path, data)
            if Path(path).parent.parent.name.startswith('000002 - ') and not marker.exists():
                import json
                marker.write_text(json.dumps({{'pid': os.getpid(), 'path': path}}))
                os.kill(os.getpid(), signal.SIGKILL)
        crawl_images._save_image = crash_after_save
""")
    return {**os.environ, "PYTHONPATH": os.pathsep.join((str(directory), str(REPO))), "PYTHONDONTWRITEBYTECODE": "1",
            "CRAWL4_AI_BASE_DIRECTORY": str(directory / "fixture-cache")}


def run_batch(root, config, vendors, env, workers, crash=False, limit=6):
    directory = root / (f"crash-{workers}" if crash else f"batch-{workers}")
    for n in range(1, workers + 1):
        profile = directory / "profiles" / f"chrome_profile_worker_{n:02}"
        profile.mkdir(parents=True)
        # The synthetic profile uses only the fixture, so it has no Google credentials.
        (profile / ".activated").touch()
    before = psutil.net_io_counters(pernic=True).get("lo")
    cmd = [sys.executable, "multi_worker.py", "--workers", str(workers), "--run-dir", str(directory),
           "--input", str(vendors), "--config", str(config), "--limit", str(limit)]
    started = previous_time = time.monotonic()
    peak_rss = peak_cpu = 0
    samples = {}
    killed = None
    review_count = {}
    with (directory / "supervisor.log").open("w") as log:
        proc = subprocess.Popen(cmd, cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            while proc.poll() is None and time.monotonic() - started < 180:
                parent = psutil.Process(proc.pid)
                used_rss = used_cpu = 0
                now = time.monotonic()
                for child in [parent, *parent.children(recursive=True)]:
                    try:
                        used_rss += child.memory_info().rss
                        cpu = sum(child.cpu_times()[:2])
                        used_cpu += max(0, cpu - samples.get(child.pid, cpu))
                        samples[child.pid] = cpu
                    except psutil.NoSuchProcess:
                        continue
                peak_rss = max(peak_rss, used_rss)
                peak_cpu = max(peak_cpu, used_cpu / (now - previous_time) if now > previous_time else 0)
                previous_time = now
                state_path = directory / "workers/worker_01/state.json"
                manifest_path = directory / "manifest.json"
                if crash and state_path.exists() and killed is None:
                    state = json.loads(state_path.read_bytes())
                    manifest = json.loads(manifest_path.read_bytes())
                    if sum(row["status"] == "done" for row in state["rows"]) == 1 and state["rows"][1]["attempts"]:
                        review_count = dict(Fixture.request_count)
                        killed = manifest["workers"][0]["pid"]
                        os.kill(killed, signal.SIGKILL)
                time.sleep(.12)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=30)
    elapsed = time.monotonic() - started
    if proc.returncode:
        for path in sorted(directory.glob("workers/*/logs/terminal.log")):
            print(path, path.read_text()[-1800:], file=sys.stderr)
        raise RuntimeError((directory / "supervisor.log").read_text())
    if crash:
        assert killed and Fixture.request_count[1] == review_count[1], "Quán đã xong bị chạy lại"
    report = json.loads(subprocess.check_output(
        [sys.executable, "multi_worker.py", "--status", "--run-dir", str(directory)], cwd=REPO, env=env
    ))
    results = {}
    for file in (directory / "merged").glob("*/vendor_info.json"):
        entry = json.loads(file.read_bytes())
        results[entry["stt"]] = (entry["total_menu_images"], entry["total_general_images"])
    assert report["status"] == "complete" and report["merge"]["files_before"] == report["merge"]["files_after"]
    assert results == {i: (2, i % 3 + 1) for i in range(1, limit + 1)}, results
    photos = sum(sum(value) for value in results.values())
    metrics = report["totals"]
    after = psutil.net_io_counters(pernic=True).get("lo")
    print(json.dumps({
        "workers": workers, "seconds": round(elapsed, 2), "vendors_per_min": round(limit * 60 / elapsed, 2),
        "images_per_min": round(photos * 60 / elapsed, 2), "seconds_per_vendor_wall": round(elapsed / limit, 2),
        "images_saved": photos, "image_attempts": metrics["image_attempts"], "process_group_peak_rss_mib": round(peak_rss / 2**20),
        "sampled_peak_cpu_cores": round(peak_cpu, 2),
        "loopback_rx_bytes": after.bytes_recv - before.bytes_recv if before and after else None,
        "loopback_tx_bytes": after.bytes_sent - before.bytes_sent if before and after else None,
        "http_429": metrics["http_429"], "http_503": metrics["http_503"], "captcha": metrics["captcha"],
        "cooldown_until": report["traffic"]["until"], "worker_killed": killed,
    }), flush=True)


def check_legacy(root, config, vendors, env):
    directory = root / "legacy"
    profile = directory / "chrome_profile"
    profile.mkdir(parents=True)
    (profile / ".activated").touch()
    settings = json.loads(config.read_bytes())
    output = directory / "output"
    legacy_config = directory / "config.json"
    legacy_config.write_text(json.dumps({
        **settings, "input_json": str(vendors), "output_dir": str(output),
        "flag_file": str(directory / "checkpoint.json"), "log_file": str(directory / "logs/crawler.log"),
    }))
    result = subprocess.run([sys.executable, "durable_crawler.py", "--profile-dir", str(profile),
                             "--config", str(legacy_config), "--state", str(directory / "state.json"),
                             "--lock-file", str(directory / "batch.lock"), "--target", "2", "--through", "2"],
                            cwd=REPO, env={**env, "CRAWL4_AI_BASE_DIRECTORY": str(directory / "cache")},
                            capture_output=True, text=True, timeout=90)
    if result.returncode:
        raise RuntimeError(result.stdout[-1800:] + result.stderr[-1800:])
    actual = {
        data["stt"]: (data["total_menu_images"], data["total_general_images"])
        for path in output.glob("*/vendor_info.json")
        for data in [json.loads(path.read_bytes())]
    }
    assert actual == {1: (2, 2), 2: (2, 3)}, actual
    print(json.dumps({"legacy_reference": actual}), flush=True)


def check_supervisor_restart(root, config, vendors, env):
    directory = root / "supervisor-restart"
    for n in (1, 2):
        profile = directory / "profiles" / f"chrome_profile_worker_{n:02}"
        profile.mkdir(parents=True)
        (profile / ".activated").touch()
    command = [sys.executable, "multi_worker.py", "--run-dir", str(directory)]
    log_path = directory / "supervisor.log"
    with log_path.open("w") as log:
        process = subprocess.Popen([*command, "--workers", "2", "--input", str(vendors),
                                    "--config", str(config), "--limit", "2"],
                                   cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            state = directory / "workers/worker_01/state.json"
            for _ in range(350):
                if state.exists() and json.loads(state.read_bytes())["rows"][0]["attempts"]:
                    break
                if process.poll() is not None:
                    raise RuntimeError(log_path.read_text())
                time.sleep(0.1)
            else:
                raise RuntimeError("Worker did not start")
            process.kill()
            process.wait(timeout=5)
            for _ in range(120):
                with (directory / "supervisor.lock").open() as handle:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        time.sleep(0.25)
                        continue
                break
            else:
                raise RuntimeError("Workers did not release the lock after supervisor exit")
            assignment = directory / "assignments/worker_01.json"
            before = assignment.read_bytes()
            restarted = subprocess.run([*command, "--resume"], cwd=REPO, env=env,
                                       stdout=log, stderr=subprocess.STDOUT, timeout=110)
            if restarted.returncode:
                raise RuntimeError(log_path.read_text())
            result = json.loads((directory / "manifest.json").read_bytes())
            assert result["status"] == "complete" and result["merge"]["folders"] == 2
            assert before == assignment.read_bytes()
            print("Supervisor SIGKILL: khóa đã nhả, resume giữ nguyên phân công và hợp nhất đủ 2 quán.", flush=True)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=30)


def check_direct_recovery(root, config, vendors, env):
    directory = root / "direct-recovery"
    for number in (1, 2):
        profile = directory / "profiles" / f"chrome_profile_worker_{number:02}"
        profile.mkdir(parents=True)
        (profile / ".activated").touch()

    def read(path):
        return json.loads(path.read_bytes())

    def sha(path):
        with path.open("rb") as file:
            return file_digest(file, "sha256").hexdigest()

    Fixture.fail_once.add("pilot-1-general-0")
    command = [sys.executable, "multi_worker.py", "--run-dir", str(directory)]
    workers = [directory / "workers" / f"worker_{number:02}" for number in (1, 2)]
    merged = directory / "merged"
    with (directory / "supervisor.log").open("w") as log:
        first = subprocess.Popen([*command, "--workers", "2", "--input", str(vendors), "--config", str(config)],
                                 cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            until = time.monotonic() + 150
            while time.monotonic() < until and first.poll() is None:
                state = workers[0] / "state.json"
                if state.exists() and (root / "worker-crash.json").exists():
                    if all(row["status"] == "done" for row in read(state)["rows"][:2]):
                        crash = read(root / "worker-crash.json")
                        recovered = Path(crash["path"])
                        recovered_identity = (recovered.stat().st_ino, recovered.stat().st_mtime_ns, sha(recovered))
                        assert (workers[0] / "checkpoint.json").is_file()
                        assert any(merged.glob("*/general/*.webp"))
                        subprocess.run([*command, "--stop"], cwd=REPO, env=env, check=True)
                        assert first.wait(timeout=45) == 130
                        break
                time.sleep(0.1)
            else:
                raise AssertionError("Pilot không dừng được sau khi khôi phục ảnh và thử lại")
        finally:
            if first.poll() is None:
                first.terminate()
                first.wait(timeout=45)

        paused = read(directory / "manifest.json")
        assert paused["status"] == "paused" and paused["merge"]["status"] == "pending"
        assert paused["workers"][0]["exit_code"] == 130
        before = dict(Fixture.picture_requests)
        assignments_before = [sha(directory / worker["assignments"]) for worker in paused["workers"]]
        incomplete = subprocess.run([*command, "--merge"], cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
        assert incomplete.returncode != 0 and not (directory / "merged-checksums.json").exists()
        subprocess.run([*command, "--resume"], cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=150)
        finished = read(directory / "manifest.json")
        assert finished["status"] == "complete" and finished["merge"]["status"] == "verified"
        assert finished["merge"]["folders"] == 12
        summaries = [read(path) for path in merged.glob("*/vendor_info.json")]
        assert len(summaries) == 12
        assert {row["stt"]: (row["total_menu_images"], row["total_general_images"]) for row in summaries} == {
            number: (2, number % 3 + 1) for number in range(1, 13)
        }
        assert assignments_before == [sha(directory / worker["assignments"]) for worker in finished["workers"]]
        assert (recovered.stat().st_ino, recovered.stat().st_mtime_ns, sha(recovered)) == recovered_identity
        assert Fixture.picture_requests["pilot-1-general-0"] == 2
        assert all(Fixture.picture_requests[name] == count for name, count in before.items()
                   if name.startswith(("pilot-1-", "pilot-2-")))
        assert all(Fixture.picture_requests[name] == 1 for name in before if name.startswith("pilot-2-"))
        assert sum(read(worker / "metrics.json")["http_503"] for worker in workers) == 1
        assert all(not (worker / "output").exists() and (worker / "state.flags").is_dir()
                   and (worker / "logs/terminal.log").is_file() for worker in workers)
        assert not list(merged.rglob("*.pending"))
        index = directory / "merged-checksums.json"
        index_hash = sha(index)
        files = read(index)
        assert len(list(merged.rglob("*.webp"))) == 48
        assert {p.relative_to(merged).as_posix() for p in merged.rglob("*") if p.is_file()} == set(files)
        for relative, entry in files.items():
            path = merged / relative
            assert path.stat().st_size == entry["size"] and sha(path) == entry["sha256"]
        subprocess.run([*command, "--merge"], cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=30)
        assert sha(index) == index_hash == finished["merge"]["checksums_sha256"]
        print(json.dumps({"vendors": 12, "workers": 2, "images": len(list(merged.rglob("*.webp"))),
                          "verified_files": len(files), "http_503": 1, "worker_killed": crash["pid"],
                          "explicit_resume": True, "worker_output_copies": 0}), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="crawl-ai-multi-pilot-") as tmp, server() as address:
        root = Path(tmp)
        vendors = root / "vendors.json"
        recovery = "--direct-recovery" in sys.argv
        vendors.write_text(json.dumps([
            {"stt": i, "title": f"Pilot {i}", "url": f"{address}/google.com/maps/place/{i}"}
            for i in range(1, 13 if recovery else 7)
        ]))
        config = root / "config.json"
        settings = json.loads((REPO / "config/crawler_config.json").read_bytes())
        settings["durable_min_delay_between_images_sec"] = 0.5
        config.write_text(json.dumps(settings))
        env = pilot_environment(root, address, recovery=recovery)
        if recovery:
            try:
                check_direct_recovery(root, config, vendors, env)
            except Exception:
                for path in sorted((root / "direct-recovery").rglob("*.log")):
                    if path.name in ("supervisor.log", "terminal.log"):
                        print(path, path.read_text()[-3000:], file=sys.stderr)
                raise
        elif "--maps-overlap" in sys.argv:
            Fixture.navigation_delay = 10
            run_batch(root, config, vendors, env, 2, limit=2)
            windows = Fixture.navigation_windows
            assert len(windows) == 2 and {window[0] for window in windows} == {1, 2}, windows
            overlap = min(window[2] for window in windows) - max(window[1] for window in windows)
            assert overlap > 0, windows
            print(json.dumps({"maps_peak": 2, "maps_overlap_seconds": round(overlap, 2),
                              "unique_vendors": 2}), flush=True)
        elif "--crash" in sys.argv:
            run_batch(root, config, vendors, env, 2, crash=True)
        elif "--supervisor-crash" in sys.argv:
            check_supervisor_restart(root, config, vendors, env)
        elif "--legacy" in sys.argv:
            check_legacy(root, config, vendors, env)
        else:
            for count in (1, 2, 3):
                run_batch(root, config, vendors, env, count)
