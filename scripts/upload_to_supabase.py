import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time as _time
import uuid
from datetime import datetime, timezone

import requests


MAX_UPLOAD_BYTES = 45 * 1024 * 1024


def _sanitize_segment(val: str | None, fallback: str = "default") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(val or "").strip()).strip("_")
    return cleaned or fallback


def build_run_token(run_id: str | None = None) -> str:
    """Build a unique per-render token combining GITHUB_RUN_ID (if any), UTC timestamp, and uuid."""
    gh_run = _sanitize_segment(run_id or os.environ.get("GITHUB_RUN_ID"), fallback="")
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    short_uid = uuid.uuid4().hex[:8]
    return f"{gh_run}_{ts}_{short_uid}" if gh_run else f"{ts}_{short_uid}"


def build_unique_object_key(
    tenant_id: str | None,
    job_id: str,
    run_token: str,
    ext: str = "mp4",
    aspect_ratio: str = "",
    render_style: str = "",
    suffix: str = "",
) -> str:
    """Build unique Supabase Storage object key: videos/{tenant_id}/{job_id}/{run_token}_..."""
    safe_tenant = _sanitize_segment(tenant_id, fallback="default")
    safe_job = _sanitize_segment(job_id, fallback="job")
    safe_token = _sanitize_segment(run_token, fallback=build_run_token())
    safe_ext = ext.lstrip(".").lower() or "mp4"

    parts = [safe_token]
    if suffix:
        parts.append(_sanitize_segment(suffix, fallback="asset"))
    if aspect_ratio:
        parts.append(_sanitize_segment(aspect_ratio.replace(":", "x"), fallback="16x9"))
    if render_style:
        parts.append(_sanitize_segment(render_style, fallback="hybrid"))

    filename = f"{'_'.join(parts)}.{safe_ext}"
    return f"videos/{safe_tenant}/{safe_job}/{filename}"


def compress_video_for_upload(input_path: str, reason: str = "size > 45 MB") -> str:
    """Re-encode video (~38 MB max target for long-form, ~8.5 MB for shorts) to fit Supabase upload."""
    fd, temp_path = tempfile.mkstemp(suffix=".mp4", prefix="compressed_")
    os.close(fd)
    before_mb = os.path.getsize(input_path) / (1024 * 1024)
    dur_sec = 60.0
    try:
        out_d = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", input_path],
            stderr=subprocess.DEVNULL,
        ).decode("utf-8").strip()
        if out_d:
            dur_sec = max(1.0, float(out_d))
    except Exception:
        pass
    target_v_kbps = max(280, min(1200, int((38 * 8192) / dur_sec - 64)))
    cmd = [
        "ffmpeg",
        "-i", input_path,
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "28",
        "-maxrate", f"{target_v_kbps}k",
        "-bufsize", f"{target_v_kbps * 2}k",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "64k",
        "-movflags", "+faststart",
        "-y",
        temp_path,
    ]
    print(f"Compressing {input_path} ({before_mb:.2f} MB, dur={dur_sec:.1f}s, maxrate={target_v_kbps}k, reason={reason}) -> {temp_path}...", flush=True)
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    after_mb = os.path.getsize(temp_path) / (1024 * 1024)
    print(f"Compressed file size: {before_mb:.2f} MB -> {after_mb:.2f} MB", flush=True)
    return temp_path


def _upload_via_signed_url(
    upload_path: str,
    job_id: str,
    tenant_id: str,
    filename: str,
    content_type: str,
    nextjs_url: str,
    webhook_secret: str,
    job_token: str = "",
) -> str:
    """Request signedUploadUrl from Next.js and stream file via HTTP PUT (R2 or Supabase)."""
    import time as _time

    sign_endpoint = f"{nextjs_url.rstrip('/')}/api/video/signed-upload-url"
    tok = (job_token or os.environ.get("JOB_TOKEN") or "").strip()
    hdrs = {"Content-Type": "application/json"}
    if webhook_secret:
        hdrs["x-webhook-secret"] = webhook_secret
    if tok:
        hdrs["x-job-token"] = tok
    req_body = {
        "tenantId": tenant_id or "default",
        "jobId": job_id or "default",
        "jobToken": tok,
        "filename": filename,
        "contentType": content_type,
    }
    resp = requests.post(sign_endpoint, json=req_body, headers=hdrs, timeout=30)
    if resp.status_code not in (200, 201):
        raise RuntimeError(f"signed-upload-url failed ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    signed_url = str(data.get("signedUploadUrl") or data.get("signedUrl") or data.get("uploadUrl") or "").strip()
    public_url = str(data.get("publicUrl") or "").strip()
    provider = str(data.get("provider") or "supabase").strip().lower()
    raw_max_bytes = data.get("maxUploadBytes")
    try:
        max_upload_bytes = int(raw_max_bytes) if raw_max_bytes is not None else MAX_UPLOAD_BYTES
    except (TypeError, ValueError):
        max_upload_bytes = MAX_UPLOAD_BYTES
    if not signed_url or not public_url:
        raise RuntimeError("signed-upload-url response missing signedUploadUrl or publicUrl")

    safe_target = signed_url.split("?", 1)[0]
    is_r2 = provider == "r2"
    # R2 S3 SigV4 presigned URLs sign Content-Type only; extra headers like x-upsert can break signature.
    put_headers = {"Content-Type": content_type} if is_r2 else {"Content-Type": content_type, "x-upsert": "true"}
    put_timeout = 300 if is_r2 else 180

    last_exc: Exception | None = None
    active_path = upload_path
    temp_precompressed: str | None = None
    compressed_413: str | None = None
    try:
        file_size = os.path.getsize(active_path)
        if active_path.lower().endswith(".mp4") and file_size > max_upload_bytes:
            temp_precompressed = compress_video_for_upload(
                active_path,
                reason=f"size > {max_upload_bytes / (1024 * 1024):.1f} MB ({provider})",
            )
            active_path = temp_precompressed

        for attempt in range(1, 4):
            try:
                cur_size = os.path.getsize(active_path)
                req_headers = {**put_headers, "Content-Length": str(cur_size)}
                print(
                    f"Uploading {active_path} ({cur_size / (1024 * 1024):.2f} MB) via {provider.upper()} signed PUT (attempt {attempt}/3) -> {safe_target}",
                    flush=True,
                )
                with open(active_path, "rb") as f:
                    put_resp = requests.put(signed_url, data=f, headers=req_headers, timeout=put_timeout)
                if put_resp.status_code in (200, 201, 204):
                    print(f"Signed-URL ({provider}) upload successful -> {public_url}", flush=True)
                    return public_url
                if (
                    not is_r2
                    and (put_resp.status_code == 413 or "EntityTooLarge" in put_resp.text)
                    and compressed_413 is None
                    and active_path.lower().endswith(".mp4")
                ):
                    compressed_413 = compress_video_for_upload(active_path, reason="HTTP 413 EntityTooLarge")
                    active_path = compressed_413
                    continue
                if put_resp.status_code >= 500 or put_resp.status_code == 429:
                    last_exc = RuntimeError(f"Signed PUT HTTP {put_resp.status_code}")
                    _time.sleep(2 * attempt)
                    continue
                raise RuntimeError(f"Signed PUT failed ({put_resp.status_code}): {put_resp.text[:300]}")
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_exc = exc
                _time.sleep(2 * attempt)
        raise RuntimeError(f"Signed PUT exhausted retries: {last_exc}")
    finally:
        for tmp_p in (temp_precompressed, compressed_413):
            if tmp_p and os.path.exists(tmp_p):
                try:
                    os.remove(tmp_p)
                except OSError:
                    pass


def upload_single_file(
    file_path: str,
    job_id: str,
    supabase_url: str = "",
    supabase_key: str = "",
    bucket: str = "media",
    content_type: str | None = None,
    remote_name: str | None = None,
    object_key: str | None = None,
    tenant_id: str = "default",
    job_token: str = "",
) -> str:
    """Upload one asset via Next.js signed-upload-url (R2/Supabase) or SUPABASE_SERVICE_KEY (local fallback)."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found at {file_path}")

    file_size = os.path.getsize(file_path)
    file_mb = file_size / (1024 * 1024)
    print(f"Prepared upload file {file_path}: {file_mb:.2f} MB ({file_size} bytes)")

    is_video = file_path.lower().endswith(".mp4")
    upload_path = file_path
    temp_compressed: str | None = None

    file_name = remote_name or os.path.basename(file_path)
    resolved_key = (object_key or f"{job_id}/{file_name}").lstrip("/")
    resolved_ctype = content_type or ("image/png" if resolved_key.lower().endswith(".png") else "video/mp4")

    nextjs_url = (os.environ.get("NEXTJS_APP_URL") or "").strip().rstrip("/")
    webhook_secret = (os.environ.get("VIDEO_WEBHOOK_SECRET") or os.environ.get("WEBHOOK_SECRET") or "").strip()

    _t0 = _time.monotonic()
    try:
        try:
            from engine.progress import report as report_progress
            report_progress("uploading", 0, {"filename": resolved_key, "size_bytes": file_size}, job_id=job_id)
        except Exception:
            pass
        if nextjs_url:
            return _upload_via_signed_url(
                upload_path=upload_path,
                job_id=job_id,
                tenant_id=tenant_id,
                filename=resolved_key,
                content_type=resolved_ctype,
                nextjs_url=nextjs_url,
                webhook_secret=webhook_secret,
                job_token=job_token,
            )

        if is_video and file_size > MAX_UPLOAD_BYTES:
            temp_compressed = compress_video_for_upload(file_path)
            upload_path = temp_compressed

        if not supabase_url or not supabase_key:
            raise RuntimeError("NEXTJS_APP_URL and SUPABASE_SERVICE_KEY/ROLE_KEY are both missing.")

        endpoint = f"{supabase_url}/storage/v1/object/{bucket}/{resolved_key}"
        headers = {
            "Authorization": f"Bearer {supabase_key}",
            "apikey": supabase_key,
            "Content-Type": resolved_ctype,
            "x-upsert": "true",
        }
        print(f"Uploading {upload_path} to {endpoint} (local key fallback)...")
        with open(upload_path, "rb") as f:
            response = requests.post(endpoint, headers=headers, data=f, timeout=120)
        if response.status_code in (400, 409) and (
            "KeyAlreadyExists" in response.text or "Duplicate" in response.text
        ):
            print(f"Object already exists ({response.status_code}); retrying with PUT...")
            with open(upload_path, "rb") as f:
                response = requests.put(endpoint, headers=headers, data=f, timeout=120)

        if response.status_code not in (200, 201):
            raise RuntimeError(
                f"Upload failed! Status code: {response.status_code}\nResponse: {response.text}"
            )
        public_url = f"{supabase_url}/storage/v1/object/public/{bucket}/{resolved_key}"
        print("Upload successful!")
        print(public_url)
        return public_url
    finally:
        try:
            from engine.telemetry import record_stage_ms
            record_stage_ms("upload_ms", int(round((_time.monotonic() - _t0) * 1000.0)))
        except Exception:
            pass
        if temp_compressed and os.path.exists(temp_compressed):
            try:
                os.remove(temp_compressed)
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser(description="Upload rendered MP4(s) to Supabase Storage")
    parser.add_argument("file_path")
    parser.add_argument("job_id")
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--result-out", default=None)
    args = parser.parse_args()

    nextjs_url = (os.environ.get("NEXTJS_APP_URL") or "").strip().rstrip("/")
    supabase_url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    supabase_key = (os.environ.get("SUPABASE_SERVICE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    bucket = (os.environ.get("SUPABASE_STORAGE_BUCKET") or "media").strip() or "media"

    if not nextjs_url and (not supabase_url or not supabase_key):
        print("Error: NEXTJS_APP_URL or SUPABASE_URL/SUPABASE_SERVICE_KEY must be set.")
        sys.exit(1)

    job_dir = os.path.dirname(os.path.abspath(args.file_path))
    meta_path = os.path.join(job_dir, "render_meta.json")
    meta = {}
    if os.path.isfile(meta_path):
        with open(meta_path, "r", encoding="utf-8") as mf:
            meta = json.load(mf)
    payload_path = os.path.join(job_dir, "payload.json")
    pdata = {}
    if os.path.isfile(payload_path):
        with open(payload_path, "r", encoding="utf-8") as pf:
            raw_p = json.load(pf)
            pdata = raw_p.get("client_payload", raw_p) if isinstance(raw_p, dict) else {}

    tenant_id = (
        os.environ.get("TENANT_ID")
        or meta.get("tenant_id")
        or pdata.get("tenant_id")
        or pdata.get("tenantId")
        or "default"
    )
    job_token = (os.environ.get("JOB_TOKEN") or str(pdata.get("job_token") or "")).strip()
    if job_token and not os.environ.get("JOB_TOKEN"):
        os.environ["JOB_TOKEN"] = job_token
    aspect_ratio = str(meta.get("aspect_ratio") or pdata.get("aspect_ratio") or "16:9")
    render_style = str(
        meta.get("render_style")
        or pdata.get("render_style")
        or pdata.get("renderStyle")
        or os.environ.get("RENDER_STYLE")
        or "hybrid"
    )
    run_token = build_run_token()

    try:
        if args.manifest and os.path.isfile(args.manifest):
            with open(args.manifest, "r", encoding="utf-8") as mf:
                items = json.load(mf)
            variations = []
            for idx_v, item in enumerate(items):
                v_path = item.get("file_path")
                if not v_path or not os.path.isfile(v_path):
                    continue
                v_key = build_unique_object_key(
                    tenant_id=tenant_id,
                    job_id=args.job_id,
                    run_token=run_token,
                    ext="mp4",
                    aspect_ratio=aspect_ratio,
                    render_style=render_style,
                    suffix=str(item.get("label") or f"var{idx_v}"),
                )
                v_url = upload_single_file(
                    v_path, args.job_id, supabase_url, supabase_key, bucket, object_key=v_key, tenant_id=tenant_id
                )
                variations.append(
                    {
                        "label": item.get("label"),
                        "hook_text": item.get("hook_text", ""),
                        "video_url": v_url,
                    }
                )
            if variations:
                primary_url = variations[0]["video_url"]
            else:
                main_key = build_unique_object_key(
                    tenant_id=tenant_id,
                    job_id=args.job_id,
                    run_token=run_token,
                    ext="mp4",
                    aspect_ratio=aspect_ratio,
                    render_style=render_style,
                )
                primary_url = upload_single_file(
                    args.file_path, args.job_id, supabase_url, supabase_key, bucket, object_key=main_key, tenant_id=tenant_id
                )
            if args.result_out:
                with open(args.result_out, "w", encoding="utf-8") as rf:
                    json.dump(
                        {"video_url": primary_url, "variations": variations},
                        rf,
                        indent=2,
                        ensure_ascii=False,
                    )
        elif meta.get("stitch_mode") == "chapter_stitch" or meta.get("is_stitched_master"):
            main_key = build_unique_object_key(
                tenant_id=tenant_id,
                job_id=args.job_id,
                run_token=run_token,
                ext="mp4",
                suffix="documentary_master",
            )
            primary_url = upload_single_file(
                args.file_path, args.job_id, supabase_url, supabase_key, bucket, object_key=main_key, tenant_id=tenant_id
            )
            result_data = {
                "video_url": primary_url,
                "stitched_video_url": primary_url,
                "is_stitched_master": True,
                "chapter_count": meta.get("chapter_count"),
                "total_duration_sec": meta.get("total_duration_sec"),
                "object_key": main_key,
            }
            sc_path = meta.get("stitched_cover_path")
            if sc_path and os.path.isfile(sc_path):
                sc_key = build_unique_object_key(
                    tenant_id=tenant_id,
                    job_id=args.job_id,
                    run_token=run_token,
                    ext="png",
                    suffix="stitched_cover",
                )
                result_data["stitched_cover_url"] = upload_single_file(
                    sc_path, args.job_id, supabase_url, supabase_key, bucket,
                    content_type="image/png", object_key=sc_key, tenant_id=tenant_id,
                )
            if args.result_out:
                try:
                    from engine.telemetry import get_render_report
                    result_data["render_report"] = get_render_report(None, args.file_path)
                except Exception:
                    pass
                with open(args.result_out, "w", encoding="utf-8") as rf:
                    json.dump(result_data, rf, indent=2, ensure_ascii=False)
        else:
            main_key = build_unique_object_key(
                tenant_id=tenant_id,
                job_id=args.job_id,
                run_token=run_token,
                ext="mp4",
                aspect_ratio=aspect_ratio,
                render_style=render_style,
            )
            primary_url = upload_single_file(
                args.file_path, args.job_id, supabase_url, supabase_key, bucket, object_key=main_key, tenant_id=tenant_id
            )
            result_data: dict = {"video_url": primary_url, "object_key": main_key}
            thumb_p = meta.get("thumbnail_path")
            if thumb_p and os.path.isfile(thumb_p):
                thumb_key = build_unique_object_key(
                    tenant_id=tenant_id,
                    job_id=args.job_id,
                    run_token=run_token,
                    ext="png",
                    suffix="thumbnail",
                )
                result_data["thumbnail_url"] = upload_single_file(
                    thumb_p, args.job_id, supabase_url, supabase_key, bucket,
                    content_type="image/png", object_key=thumb_key, tenant_id=tenant_id,
                )
            reel_p = meta.get("reel_cover_path")
            if reel_p and os.path.isfile(reel_p):
                reel_key = build_unique_object_key(
                    tenant_id=tenant_id,
                    job_id=args.job_id,
                    run_token=run_token,
                    ext="png",
                    suffix="reel_cover",
                )
                result_data["reel_cover_url"] = upload_single_file(
                    reel_p, args.job_id, supabase_url, supabase_key, bucket,
                    content_type="image/png", object_key=reel_key, tenant_id=tenant_id,
                )
            if args.result_out:
                try:
                    from engine.telemetry import get_render_report
                    result_data["render_report"] = get_render_report(None, args.file_path)
                except Exception:
                    pass
                with open(args.result_out, "w", encoding="utf-8") as rf:
                    json.dump(result_data, rf, indent=2, ensure_ascii=False)
    except Exception as exc:
        print(str(exc))
        sys.exit(1)


if __name__ == "__main__":
    main()
