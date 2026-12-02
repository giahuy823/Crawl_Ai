import argparse
import asyncio
import base64
from datetime import datetime
from io import BytesIO
import json
import os
import shutil
import time
import httpx
from PIL import Image, ImageOps

DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_INPUT_DIR = "output"
DEFAULT_FILTERED_DIR = "output_filtered"
DEFAULT_LOG_FILE = "data/logs/filter_ai.log"
DEFAULT_FLAG_FILE = "data/progress/filter_flag.json"
DEFAULT_MAX_SIDE = 512
DEFAULT_BATCH_SIZE = 13
DEFAULT_VENDOR_CONCURRENCY = 3
DEFAULT_MEDIA_RESOLUTION = "MEDIA_RESOLUTION_LOW"
IMAGE_EXTENSIONS = (".webp", ".jpg", ".jpeg", ".png")
DEFAULT_ENV_KEY = "GEMINI_API_KEY"

class FilterLogger:
    """Ghi log quá trình lọc và lưu lịch sử các phiên chạy ra file."""

    def __init__(self, log_file: str):
        self.log_file = log_file
        if log_file:
            log_dir = os.path.dirname(log_file)
            if log_dir:
                os.makedirs(log_dir, exist_ok=True)

    def _write(self, text: str) -> None:
        print(text, flush=True)
        if self.log_file:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(text + "\n")

    def log(self, message: str) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        self._write(f"[{now}] {message}")

    def raw(self, message: str) -> None:
        self._write(message)


def _default_flag_state() -> dict:
    return {
        "current_index": 0,
        "total_vendors": 0,
        "last_vendor": "",
        "completed_vendors": [],
        "failed_vendors": [],
    }


def _load_flag(flag_file: str) -> dict:
    if not flag_file or not os.path.exists(flag_file):
        return _default_flag_state()
    try:
        with open(flag_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            base = _default_flag_state()
            base.update(data)
            if not isinstance(base.get("completed_vendors"), list):
                base["completed_vendors"] = []
            if not isinstance(base.get("failed_vendors"), list):
                base["failed_vendors"] = []
            return base
    except Exception:
        pass
    return _default_flag_state()


def _save_flag(flag_file: str, state: dict) -> None:
    if not flag_file:
        return
    flag_dir = os.path.dirname(flag_file)
    if flag_dir:
        os.makedirs(flag_dir, exist_ok=True)
    tmp_path = f"{flag_file}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, flag_file)

_BASE_PROMPT_RULES = """Phân loại ảnh quán ăn, quyết định keep (true/false):
GIỮ (keep=true): mặt tiền/bảng hiệu/sân vườn/không gian ngoài trời; không gian trong quán có bàn ghế/quầy bar/nội thất; hoặc góc chụp rộng thấy rõ không gian quán/bàn ghế (>=60% khung hình), đồ ăn, con người chỉ là phần phụ.
LOẠI (keep=false): cận món ăn/ly nước hoặc chụp hướng vào đĩa đồ ăn/mặt bàn (>50% khung hình); tờ menu/bảng giá/hóa đơn/poster chữ; selfie/chân dung che không gian/ảnh hỏng, ảnh đoàn khách nhưng không liên quan đến không gian."""


def build_system_prompt(include_reason: bool = False) -> str:
    if include_reason:
        return (
            _BASE_PROMPT_RULES
            + '\nTrả JSON array: [{"index":1,"category":"exterior|interior_seating|space_with_food|food_closeup|menu_or_text|other","keep":true,"reason":"<=12 từ tiếng Việt"}]'
        )
    return (
        _BASE_PROMPT_RULES
        + '\nTrả JSON array (chỉ 2 trường): [{"index":1,"keep":true}]'
    )


def load_env_file(env_path: str = ".env") -> dict[str, str]:
    """Đọc các biến môi trường từ file .env cục bộ."""
    env_vars: dict[str, str] = {}
    if not os.path.exists(env_path):
        return env_vars
    with open(env_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            env_vars[key.strip()] = val.strip().strip('"').strip("'")
    return env_vars

def resolve_gemini_api_key(env_path: str = ".env", preferred_key: str | None = None) -> tuple[str, str]:
    file_env = load_env_file(env_path)
    key_name = (preferred_key or DEFAULT_ENV_KEY).strip()
    val = (file_env.get(key_name) or os.environ.get(key_name) or "").strip()
    if val:
        return key_name, val
    raise RuntimeError(
        f"Không tìm thấy {key_name} trong {env_path} hoặc biến môi trường."
    )


def encode_image_for_ai(img_path: str, max_side: int = DEFAULT_MAX_SIDE, quality: int = 75) -> str:
    """Thu nhỏ bản copy tạm trên RAM để gửi AI nhanh & tiết kiệm token, không sửa file gốc."""
    with Image.open(img_path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        elif img.mode == "L":
            img = img.convert("RGB")
        if max(img.size) > max_side:
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")


def _extract_json_array(raw_text: str) -> list[dict]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    parsed = json.loads(text)
    if isinstance(parsed, dict) and isinstance(parsed.get("results"), list):
        parsed = parsed["results"]
    if not isinstance(parsed, list):
        raise ValueError("Phản hồi AI không phải JSON array.")
    return [item for item in parsed if isinstance(item, dict)]


async def _call_gemini_batch(
    client: httpx.AsyncClient,
    api_key: str,
    model: str,
    batch_items: list[tuple[int, str]],
    max_side: int = DEFAULT_MAX_SIDE,
    media_resolution: str = DEFAULT_MEDIA_RESOLUTION,
    include_reason: bool = False,
    max_retries: int = 3,
    timeout_sec: float = 45.0,
) -> tuple[dict[int, dict], dict[str, int]]:
    """Gửi một nhóm ảnh (1..batch_size) tới Gemini để phân loại đồng thời."""
    encoded_list = await asyncio.gather(
        *(asyncio.to_thread(encode_image_for_ai, img_path, max_side) for _, img_path in batch_items),
        return_exceptions=True,
    )
    valid_items: list[tuple[int, str]] = []
    for (idx, _), encoded in zip(batch_items, encoded_list):
        if isinstance(encoded, Exception):
            continue
        valid_items.append((idx, encoded))

    if not valid_items:
        return {}, {"prompt": 0, "output": 0, "total": 0}

    parts: list[dict] = [{"text": f"Index: {[idx for idx, _ in valid_items]}"}]
    for idx, b64 in valid_items:
        parts.append({"text": f"#{idx}"})
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": b64}})

    gen_cfg: dict = {
        "temperature": 0.1,
        "responseMimeType": "application/json",
    }
    if media_resolution and media_resolution != "DEFAULT":
        gen_cfg["mediaResolution"] = media_resolution
    payload = {
        "systemInstruction": {"parts": [{"text": build_system_prompt(include_reason=include_reason)}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_cfg,
    }

    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    last_err: str | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = await client.post(endpoint, json=payload, timeout=timeout_sec)
            if resp.status_code == 200:
                data = resp.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    raise ValueError("Gemini trả về rỗng (không có candidates).")
                raw_text = "".join(
                    p.get("text", "") for p in candidates[0].get("content", {}).get("parts", [])
                )
                items = _extract_json_array(raw_text)
                mapped: dict[int, dict] = {}
                for item in items:
                    if "index" not in item:
                        continue
                    idx_val = int(item["index"])
                    mapped[idx_val] = {
                        "keep": bool(item.get("keep", False)),
                        "category": str(item.get("category") or "other").strip(),
                        "reason": str(item.get("reason") or "").strip(),
                    }
                u = data.get("usageMetadata") or {}
                usage = {
                    "prompt": int(u.get("promptTokenCount", 0)),
                    "output": int(u.get("candidatesTokenCount", 0)),
                    "total": int(u.get("totalTokenCount", 0)),
                }
                return mapped, usage

            try:
                err_msg = resp.json().get("error", {}).get("message", resp.text[:250])
            except Exception:
                err_msg = resp.text[:250]
            last_err = f"HTTP {resp.status_code}: {err_msg}"

            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                wait_sec = 3.0 * (2 ** attempt)
                await asyncio.sleep(wait_sec)
                continue
            raise RuntimeError(last_err)
        except (httpx.TimeoutException, httpx.TransportError, ValueError, json.JSONDecodeError) as e:
            last_err = str(e)
            if attempt < max_retries:
                await asyncio.sleep(2.0 * (attempt + 1))
                continue
            raise RuntimeError(last_err) from e

    raise RuntimeError(last_err or "Gọi Gemini API thất bại.")


async def classify_vendor_images(
    client: httpx.AsyncClient,
    api_key: str,
    model: str,
    image_paths: list[str],
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_side: int = DEFAULT_MAX_SIDE,
    media_resolution: str = DEFAULT_MEDIA_RESOLUTION,
    concurrency: int = 2,
    include_reason: bool = False,
) -> tuple[list[dict], dict[str, int]]:
    """Phân loại toàn bộ ảnh general của 1 quán theo lô, tự bù nếu thiếu index."""
    indexed = list(enumerate(image_paths, 1))
    chunks = [indexed[i:i + batch_size] for i in range(0, len(indexed), max(1, batch_size))]
    sem = asyncio.Semaphore(max(1, concurrency))
    results_map: dict[int, dict] = {}
    usage_totals = {"prompt": 0, "output": 0, "total": 0}

    async def _run_chunk(chunk: list[tuple[int, str]]) -> None:
        async with sem:
            mapped, usage = await _call_gemini_batch(
                client,
                api_key,
                model,
                chunk,
                max_side=max_side,
                media_resolution=media_resolution,
                include_reason=include_reason,
            )
            results_map.update(mapped)
            for k in usage_totals:
                usage_totals[k] += usage[k]

    await asyncio.gather(*(_run_chunk(c) for c in chunks))

    missing = [(idx, path) for idx, path in indexed if idx not in results_map]
    for idx, path in missing:
        async with sem:
            single_map, usage = await _call_gemini_batch(
                client,
                api_key,
                model,
                [(idx, path)],
                max_side=max_side,
                media_resolution=media_resolution,
                include_reason=include_reason,
            )
            for k in usage_totals:
                usage_totals[k] += usage[k]
            if idx in single_map:
                results_map[idx] = single_map[idx]

    final_records: list[dict] = []
    for idx, path in indexed:
        verdict = results_map.get(idx) or {
            "keep": False,
            "category": "error",
            "reason": "Không nhận được kết quả phân loại từ AI",
        }
        final_records.append({
            "index": idx,
            "file": os.path.basename(path),
            "path": path,
            "keep": bool(verdict["keep"]),
            "category": verdict["category"],
            "reason": verdict["reason"],
        })
    return final_records, usage_totals


def _load_existing_url_map(general_json_path: str) -> dict[str, str]:
    if not os.path.exists(general_json_path):
        return {}
    try:
        with open(general_json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return {}
        url_map: dict[str, str] = {}
        for item in data:
            if not isinstance(item, dict):
                continue
            fname = item.get("file_name") or item.get("file")
            url = item.get("url")
            if fname and url:
                url_map[str(fname)] = str(url)
        return url_map
    except Exception:
        return {}


def _sync_kept_general_dir(
    kept: list[dict],
    target_general_dir: str,
    url_map: dict[str, str],
    copy_from_source: bool,
) -> list[dict]:
    """Lưu hoặc đánh số lại ảnh đạt chuẩn (general_01..) và giữ nguyên cấu trúc general_images_info.json."""
    os.makedirs(target_general_dir, exist_ok=True)
    kept_info_list: list[dict] = []

    if copy_from_source:
        for old_f in os.listdir(target_general_dir):
            old_p = os.path.join(target_general_dir, old_f)
            if os.path.isfile(old_p):
                os.remove(old_p)
        for new_idx, r in enumerate(kept, 1):
            ext = os.path.splitext(r["file"])[1] or ".webp"
            new_name = f"general_{new_idx:02d}{ext}"
            shutil.copy2(r["path"], os.path.join(target_general_dir, new_name))
            entry = {"file_name": new_name}
            if r["file"] in url_map:
                entry["url"] = url_map[r["file"]]
            kept_info_list.append(entry)
    else:
        temp_items: list[tuple[int, dict, str, str]] = []
        for new_idx, r in enumerate(kept, 1):
            ext = os.path.splitext(r["file"])[1] or ".webp"
            new_name = f"general_{new_idx:02d}{ext}"
            tmp_path = os.path.join(target_general_dir, f"__keep_tmp_{new_idx:02d}{ext}")
            if os.path.exists(r["path"]):
                os.replace(r["path"], tmp_path)
            temp_items.append((new_idx, r, tmp_path, new_name))

        for new_idx, r, tmp_path, new_name in temp_items:
            final_path = os.path.join(target_general_dir, new_name)
            if os.path.exists(tmp_path):
                os.replace(tmp_path, final_path)
            entry = {"file_name": new_name}
            if r["file"] in url_map:
                entry["url"] = url_map[r["file"]]
            kept_info_list.append(entry)

    with open(os.path.join(target_general_dir, "general_images_info.json"), "w", encoding="utf-8") as f:
        json.dump(kept_info_list, f, ensure_ascii=False, indent=2)
    return kept_info_list


def _update_vendor_info_count(vendor_info_path: str, kept_count: int) -> None:
    if not os.path.exists(vendor_info_path):
        return
    try:
        with open(vendor_info_path, "r", encoding="utf-8") as f:
            info = json.load(f)
        if isinstance(info, dict):
            info["total_general_images"] = kept_count
            info["ai_filtered"] = True
            with open(vendor_info_path, "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _apply_vendor_output(
    vendor_dir: str,
    vendor_name: str,
    records: list[dict],
    mode: str,
    filtered_dir: str,
    include_menu: bool = True,
) -> dict:
    """Thực thi chế độ overwrite / copy / move / dry-run / delete và cập nhật JSON gốc."""
    general_dir = os.path.join(vendor_dir, "general")
    general_json_path = os.path.join(general_dir, "general_images_info.json")
    url_map = _load_existing_url_map(general_json_path)

    kept = [r for r in records if r["keep"]]
    rejected = [r for r in records if not r["keep"]]

    report_payload = {
        "vendor_name": vendor_name,
        "total_checked": len(records),
        "kept_count": len(kept),
        "rejected_count": len(rejected),
    }

    if mode == "copy":
        dst_vendor = os.path.join(filtered_dir, vendor_name)
        dst_general = os.path.join(dst_vendor, "general")
        _sync_kept_general_dir(kept, dst_general, url_map, copy_from_source=True)

        if include_menu:
            src_menu = os.path.join(vendor_dir, "menu")
            dst_menu = os.path.join(dst_vendor, "menu")
            if os.path.isdir(src_menu):
                shutil.copytree(src_menu, dst_menu, dirs_exist_ok=True)

        src_info = os.path.join(vendor_dir, "vendor_info.json")
        dst_info = os.path.join(dst_vendor, "vendor_info.json")
        if os.path.exists(src_info):
            shutil.copy2(src_info, dst_info)
            _update_vendor_info_count(dst_info, len(kept))
        return report_payload

    if mode in ("overwrite", "delete"):
        for r in rejected:
            if os.path.exists(r["path"]):
                os.remove(r["path"])
        _sync_kept_general_dir(kept, general_dir, url_map, copy_from_source=False)
        _update_vendor_info_count(os.path.join(vendor_dir, "vendor_info.json"), len(kept))

    elif mode == "move":
        rej_dir = os.path.join(vendor_dir, "general_rejected")
        os.makedirs(rej_dir, exist_ok=True)
        for r in rejected:
            if os.path.exists(r["path"]):
                shutil.move(r["path"], os.path.join(rej_dir, r["file"]))
        _sync_kept_general_dir(kept, general_dir, url_map, copy_from_source=False)
        _update_vendor_info_count(os.path.join(vendor_dir, "vendor_info.json"), len(kept))

    return report_payload


def _discover_vendors(input_dir: str, vendor_filter: str | None = None, limit: int = 0) -> list[str]:
    if not os.path.isdir(input_dir):
        raise FileNotFoundError(f"Không tìm thấy thư mục đầu vào: {input_dir}")
    dirs = []
    for name in sorted(os.listdir(input_dir)):
        vpath = os.path.join(input_dir, name)
        if not os.path.isdir(vpath):
            continue
        if vendor_filter and vendor_filter.lower() not in name.lower():
            continue
        gpath = os.path.join(vpath, "general")
        if not os.path.isdir(gpath):
            continue
        dirs.append(vpath)
    if limit > 0:
        dirs = dirs[:limit]
    return dirs


def _list_general_images(vendor_dir: str) -> list[str]:
    gpath = os.path.join(vendor_dir, "general")
    files = [
        os.path.join(gpath, f)
        for f in sorted(os.listdir(gpath))
        if f.lower().endswith(IMAGE_EXTENSIONS) and os.path.isfile(os.path.join(gpath, f))
    ]
    return files


async def run_filter(args: argparse.Namespace) -> int:
    logger = FilterLogger(args.log_file)
    resume = not args.no_resume and not args.force
    flag_state = _load_flag(args.flag_file) if resume else _default_flag_state()
    completed_set = set(flag_state.get("completed_vendors", []))
    flag_state["total_vendors"] = 0

    key_name, api_key = resolve_gemini_api_key(args.env_file, preferred_key=args.env_key)
    vendor_dirs = _discover_vendors(args.input_dir, vendor_filter=args.vendor, limit=args.limit)
    if not vendor_dirs:
        logger.log(f"Không tìm thấy thư mục quán nào có ảnh general/ trong: {args.input_dir}")
        return 0

    flag_state["total_vendors"] = len(vendor_dirs)
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    logger.raw(f"\n=== PHIÊN LỌC AI: {started_at} ===")
    logger.log(
        f"BẮT ĐẦU LỌC AI: {len(vendor_dirs)} quán | Model={args.model} | "
        f"Key={key_name} | Mode={args.mode} | VendorParallel={args.vendor_concurrency} | "
        f"BatchSize={args.batch_size} | MediaRes={args.media_resolution} | Resume={resume}"
    )

    t0 = time.monotonic()
    total_checked = 0
    total_kept = 0
    total_rejected = 0
    processed_done = 0
    skipped_done = 0
    failed_vendors: list[dict] = []
    interrupted = False
    vendor_sem = asyncio.Semaphore(max(1, args.vendor_concurrency))

    async def _process_vendor(idx: int, vdir: str) -> None:
        nonlocal total_checked, total_kept, total_rejected, processed_done, skipped_done
        vname = os.path.basename(vdir)
        if resume and vname in completed_set:
            skipped_done += 1
            logger.log(f"[{idx}/{len(vendor_dirs)}] SKIP (đã lọc theo file cờ): {vname}")
            return

        images = _list_general_images(vdir)
        if not images:
            logger.log(f"[{idx}/{len(vendor_dirs)}] SKIP (0 ảnh general): {vname}")
            return

        async with vendor_sem:
            logger.log(f"[{idx}/{len(vendor_dirs)}] Đang lọc {len(images)} ảnh: {vname} ...")
            try:
                records, _ = await classify_vendor_images(
                    client=client,
                    api_key=api_key,
                    model=args.model,
                    image_paths=images,
                    batch_size=args.batch_size,
                    max_side=args.max_side,
                    media_resolution=args.media_resolution,
                    concurrency=args.concurrency,
                    include_reason=args.show_details,
                )
                report = _apply_vendor_output(
                    vendor_dir=vdir,
                    vendor_name=vname,
                    records=records,
                    mode=args.mode,
                    filtered_dir=args.filtered_dir,
                    include_menu=not args.no_menu,
                )
            except (KeyboardInterrupt, asyncio.CancelledError):
                raise
            except Exception as exc:
                err_entry = {
                    "vendor": vname,
                    "error": str(exc),
                }
                failed_vendors.append(err_entry)
                flag_state["failed_vendors"] = [
                    f for f in flag_state["failed_vendors"] if f.get("vendor") != vname
                ] + [err_entry]
                _save_flag(args.flag_file, flag_state)
                logger.log(f"[{idx}/{len(vendor_dirs)}] [LOI] {vname}: {exc}")
                return

            processed_done += 1
            total_checked += report["total_checked"]
            total_kept += report["kept_count"]
            total_rejected += report["rejected_count"]

            completed_set.add(vname)
            flag_state["current_index"] = len(completed_set)
            flag_state["last_vendor"] = vname
            flag_state["completed_vendors"] = sorted(completed_set)
            flag_state["failed_vendors"] = [
                f for f in flag_state["failed_vendors"] if f.get("vendor") != vname
            ]
            _save_flag(args.flag_file, flag_state)

            logger.log(
                f"[{idx}/{len(vendor_dirs)}] XONG: Giữ {report['kept_count']}/{report['total_checked']} "
                f"(Loại {report['rejected_count']}) - {vname}"
            )
            if args.show_details:
                for r in records:
                    tag = "GIU " if r["keep"] else "LOAI"
                    suffix = f": {r['reason']}" if r["reason"] else ""
                    logger.raw(f"    [{tag}] {r['file']} ({r['category']}){suffix}")

    async with httpx.AsyncClient() as client:
        tasks = [asyncio.create_task(_process_vendor(idx, vdir)) for idx, vdir in enumerate(vendor_dirs, 1)]
        try:
            await asyncio.gather(*tasks)
        except (KeyboardInterrupt, asyncio.CancelledError):
            interrupted = True
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            _save_flag(args.flag_file, flag_state)
            logger.log("[STOP] Đã nhận tín hiệu dừng (Ctrl+C). File cờ đã được lưu để chạy tiếp.")

    elapsed = time.monotonic() - t0
    status_text = "DỪNG BỞI NGƯỜI DÙNG (Ctrl+C)" if interrupted else "HOÀN TẤT"
    _save_flag(args.flag_file, flag_state)

    logger.raw("\n" + "=" * 65)
    logger.raw("THỐNG KÊ LỌC ẢNH KHÔNG GIAN QUÁN (filter_Ai)")
    logger.raw("=" * 65)
    logger.raw(f"  Trạng thái phiên   : {status_text}")
    logger.raw(f"  Quán đã lọc xong   : {processed_done}/{len(vendor_dirs)} (bỏ qua theo cờ: {skipped_done})")
    if failed_vendors:
        logger.raw(f"  Quán lỗi (đã bỏ qua): {len(failed_vendors)}")
    logger.raw(f"  Tổng ảnh đã chấm   : {total_checked}")
    logger.raw(f"  Ảnh GIỮ (không gian): {total_kept}")
    logger.raw(f"  Ảnh LOẠI (món/khác): {total_rejected}")
    out_display = args.filtered_dir if args.mode == "copy" else args.input_dir
    logger.raw(f"  Thư mục đầu ra     : {os.path.abspath(out_display)}")
    if args.log_file:
        logger.raw(f"  File log (lịch sử) : {os.path.abspath(args.log_file)}")
    if args.flag_file:
        logger.raw(f"  File cờ (Resume)   : {os.path.abspath(args.flag_file)}")
    logger.raw(f"  Thời gian chạy     : {elapsed:.1f}s")
    if failed_vendors:
        logger.raw("  Danh sách quán lỗi:")
        for fv in failed_vendors:
            logger.raw(f"    - {fv['vendor']}: {fv['error']}")
    logger.raw("=" * 65)
    return 130 if interrupted else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Lọc ảnh không gian quán hàng loạt bằng Gemini AI")
    parser.add_argument("--input-dir", default=DEFAULT_INPUT_DIR, help="Thư mục gốc chứa các quán (mặc định: output)")
    parser.add_argument("--filtered-dir", default=DEFAULT_FILTERED_DIR, help="Thư mục lưu kết quả khi dùng mode=copy")
    parser.add_argument("--log-file", default=DEFAULT_LOG_FILE, help=f"File log lưu lịch sử chạy (mặc định: {DEFAULT_LOG_FILE})")
    parser.add_argument("--flag-file", default=DEFAULT_FLAG_FILE, help=f"File cờ lưu tiến độ giống crawler_flag.json (mặc định: {DEFAULT_FLAG_FILE})")
    parser.add_argument("--vendor", help="Chỉ lọc các quán có tên chứa chuỗi này")
    parser.add_argument("--limit", type=int, default=0, help="Giới hạn số quán chạy thử (0 = tất cả)")
    parser.add_argument(
        "--mode",
        choices=("overwrite", "copy", "move", "dry-run", "delete"),
        default="overwrite",
        help="Cách xử lý ảnh (mặc định: overwrite trực tiếp lên thư mục output/)",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Model Gemini (mặc định: {DEFAULT_MODEL})")
    parser.add_argument("--env-file", default=".env", help="Đường dẫn file .env chứa API key")
    parser.add_argument("--env-key", help="Tên biến API key muốn ép dùng trong .env (vd: GEMINI_API_KEY3)")
    parser.add_argument("--vendor-concurrency", type=int, default=DEFAULT_VENDOR_CONCURRENCY, help=f"Số quán lọc song song cùng lúc (mặc định: {DEFAULT_VENDOR_CONCURRENCY})")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help=f"Số ảnh gộp trong 1 request Gemini (mặc định: {DEFAULT_BATCH_SIZE})")
    parser.add_argument("--concurrency", type=int, default=2, help="Số request AI song song mỗi quán")
    parser.add_argument("--max-side", type=int, default=DEFAULT_MAX_SIDE, help=f"Kích thước cạnh tối đa gửi cho AI chấm (px, mặc định: {DEFAULT_MAX_SIDE})")
    parser.add_argument(
        "--media-resolution",
        choices=("MEDIA_RESOLUTION_LOW", "MEDIA_RESOLUTION_MEDIUM", "MEDIA_RESOLUTION_HIGH", "DEFAULT"),
        default=DEFAULT_MEDIA_RESOLUTION,
        help="Mức phân giải token ảnh Gemini (MEDIA_RESOLUTION_LOW tiết kiệm ~4x token)",
    )
    parser.add_argument("--no-menu", action="store_true", help="Không copy thư mục menu/ sang output_filtered")
    parser.add_argument("--no-resume", action="store_true", help="Chạy lại từ đầu, bỏ qua file cờ cũ")
    parser.add_argument("--force", action="store_true", help="Chạy lọc lại toàn bộ (tương đương --no-resume)")
    parser.add_argument("--show-details", action="store_true", help="In chi tiết từng ảnh giữ/loại (kèm lý do) ra console")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    try:
        raise SystemExit(asyncio.run(run_filter(args)))
    except KeyboardInterrupt:
        raise SystemExit(130)


if __name__ == "__main__":
    main()
