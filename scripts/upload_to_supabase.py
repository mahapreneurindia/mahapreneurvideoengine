import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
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


def compress_video_for_upload(input_path: str) -> str:
    """Re-encode video to stay comfortably below Supabase's 50 MB upload limit."""
    fd, temp_path = tempfile.mkstemp(suffix=".mp4", prefix="compressed_")
    os.close(fd)
    cmd = [
        "ffmpeg",
        "-i", input_path,
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "30",
        "-maxrate", "1800k",
        "-bufsize", "3600k",
        "-c:a", "aac",
        "-b:a", "96k",
        "-movflags", "+faststart",
        "-y",
        temp_path,
    ]
    print(f"File exceeds 45 MB; compressing {input_path} -> {temp_path}...")
    subprocess.run(cmd, check=True)
    compressed_mb = os.path.getsize(temp_path) / (1024 * 1024)
    print(f"Compressed file size: {compressed_mb:.2f} MB")
    return temp_path


def upload_single_file(
    file_path: str,
    job_id: str,
    supabase_url: str,
    supabase_key: str,
    bucket: str = "media",
    content_type: str | None = None,
    remote_name: str | None = None,
    object_key: str | None = None,
) -> str:
    """Upload one asset (MP4/PNG) to Supabase Storage idempotently with 45MB safeguard."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"File not found at {file_path}")

    file_size = os.path.getsize(file_path)
    file_mb = file_size / (1024 * 1024)
    print(f"Prepared upload file {file_path}: {file_mb:.2f} MB ({file_size} bytes)")

    is_video = file_path.lower().endswith(".mp4")
    upload_path = file_path
    temp_compressed: str | None = None
    if is_video and file_size > MAX_UPLOAD_BYTES:
        temp_compressed = compress_video_for_upload(file_path)
        upload_path = temp_compressed

    file_name = remote_name or os.path.basename(file_path)
    resolved_key = (object_key or f"{job_id}/{file_name}").lstrip("/")
    resolved_ctype = content_type or ("image/png" if resolved_key.lower().endswith(".png") else "video/mp4")
    endpoint = f"{supabase_url}/storage/v1/object/{bucket}/{resolved_key}"
    headers = {
        "Authorization": f"Bearer {supabase_key}",
        "apikey": supabase_key,
        "Content-Type": resolved_ctype,
        "x-upsert": "true",
    }

    try:
        print(f"Uploading {upload_path} to {endpoint}...")
        with open(upload_path, "rb") as f:
            response = requests.post(endpoint, headers=headers, data=f, timeout=120)
        if response.status_code in (400, 409) and (
            "KeyAlreadyExists" in response.text or "Duplicate" in response.text
        ):
            print(f"Object already exists ({response.status_code}); retrying with PUT...")
            with open(upload_path, "rb") as f:
                response = requests.put(endpoint, headers=headers, data=f, timeout=120)
    finally:
        if temp_compressed and os.path.exists(temp_compressed):
            try:
                os.remove(temp_compressed)
            except OSError:
                pass

    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"Upload failed! Status code: {response.status_code}\nResponse: {response.text}"
        )

    public_url = f"{supabase_url}/storage/v1/object/public/{bucket}/{resolved_key}"
    print("Upload successful!")
    print(public_url)
    return public_url


def main():
    parser = argparse.ArgumentParser(description="Upload rendered MP4(s) to Supabase Storage")
    parser.add_argument("file_path")
    parser.add_argument("job_id")
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--result-out", default=None)
    args = parser.parse_args()

    supabase_url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    supabase_key = os.environ.get("SUPABASE_SERVICE_KEY")
    bucket = (os.environ.get("SUPABASE_STORAGE_BUCKET") or "media").strip() or "media"

    if not supabase_url or not supabase_key:
        print("Error: SUPABASE_URL or SUPABASE_SERVICE_KEY environment variables missing.")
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
                    v_path, args.job_id, supabase_url, supabase_key, bucket, object_key=v_key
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
                    args.file_path, args.job_id, supabase_url, supabase_key, bucket, object_key=main_key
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
                args.file_path, args.job_id, supabase_url, supabase_key, bucket, object_key=main_key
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
                    content_type="image/png", object_key=sc_key,
                )
            if args.result_out:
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
                args.file_path, args.job_id, supabase_url, supabase_key, bucket, object_key=main_key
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
                    content_type="image/png", object_key=thumb_key,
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
                    content_type="image/png", object_key=reel_key,
                )
            if args.result_out:
                with open(args.result_out, "w", encoding="utf-8") as rf:
                    json.dump(result_data, rf, indent=2, ensure_ascii=False)
    except Exception as exc:
        print(str(exc))
        sys.exit(1)


if __name__ == "__main__":
    main()
