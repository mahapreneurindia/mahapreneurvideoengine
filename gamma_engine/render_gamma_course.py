import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
import zipfile

import requests

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from course_engine.tts_engine import create_silence_wav, get_audio_duration, synthesize_chapter_audio

GAMMA_API_BASE = "https://public-api.gamma.app/v1.0"
WORK_DIR = "/tmp/video-job"
POLL_INTERVAL_SEC = 5.0
POLL_TIMEOUT_SEC = 240.0  # 4 minutes cap


def _natural_sort_key(path: str) -> list:
    base = os.path.basename(path)
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", base)]


def _resolve_gamma_and_tts_lang(raw_lang: str) -> tuple[str, str, str]:
    """Map EN/HI/MR or BCP-47 tags into (gamma_lang_code, language_label, sarvam_lang_code)."""
    low = (raw_lang or "en-IN").strip().lower()
    if low in ("mr", "mr-in", "marathi"):
        return "mr", "Marathi", "mr-IN"
    if low in ("hi", "hi-in", "hindi"):
        return "hi", "Hindi", "hi-IN"
    return "en", "English", "en-IN"


def _build_gamma_image_options(raw_source: str | None) -> dict:
    """Build Gamma imageOptions from pexels | pictographic | aiGenerated (default pexels)."""
    norm = (raw_source or "pexels").strip()
    if norm == "aiGenerated":
        return {
            "source": "aiGenerated",
            "style": "clean minimalist editorial illustration, strictly NO embedded text, NO words, NO labels, NO watermarks",
        }
    if norm == "pictographic":
        return {"source": "pictographic"}
    return {"source": "pexels"}


def _gamma_headers(api_key: str) -> dict[str, str]:
    return {
        "X-API-KEY": api_key,
        "Content-Type": "application/json",
    }


def _poll_gamma_job(endpoint: str, api_key: str, label: str) -> dict:
    """Poll a Gamma v1.0 generation or export endpoint every 5s up to 15 minutes."""
    deadline = time.time() + POLL_TIMEOUT_SEC
    headers = {"X-API-KEY": api_key}
    while time.time() < deadline:
        resp = requests.get(endpoint, headers=headers, timeout=30)
        if resp.status_code == 429:
            retry_after = resp.headers.get("Retry-After")
            try:
                wait_s = max(5.0, min(30.0, float(retry_after))) if retry_after else random.uniform(10.0, 20.0)
            except (TypeError, ValueError):
                wait_s = random.uniform(10.0, 20.0)
            print(f"Gamma poll HTTP 429 for {label}; backing off {wait_s:.1f}s...")
            time.sleep(wait_s)
            continue
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Gamma poll failed for {label} ({resp.status_code}): {resp.text}")
        data = resp.json()
        status = str(data.get("status") or "").lower()
        print(f"Gamma {label} status: {status}")
        if status == "completed":
            return data
        if status in ("failed", "error", "cancelled"):
            raise RuntimeError(f"Gamma {label} failed: {data.get('error') or data.get('message') or status}")
        time.sleep(POLL_INTERVAL_SEC)
    raise TimeoutError(f"Gamma {label} timed out after {POLL_TIMEOUT_SEC}s")


def _download_binary(url: str, out_path: str, label: str) -> str:
    """Download a binary file without logging the raw URL."""
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    resp = requests.get(url, timeout=120, stream=True)
    resp.raise_for_status()
    with open(out_path, "wb") as fh:
        for chunk in resp.iter_content(chunk_size=65536):
            if chunk:
                fh.write(chunk)
    print(f"Downloaded Gamma {label} artifact -> {out_path} ({os.path.getsize(out_path)} bytes)")
    return out_path


def _extract_sorted_pngs(zip_path: str, out_dir: str) -> list[str]:
    """Extract PNG slides from Gamma export archive in natural numeric order."""
    os.makedirs(out_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(out_dir)

    pngs: list[str] = []
    for root, _, files in os.walk(out_dir):
        for fname in files:
            if fname.lower().endswith(".png"):
                pngs.append(os.path.join(root, fname))
    pngs.sort(key=_natural_sort_key)
    print(f"Extracted {len(pngs)} PNG slide(s) from archive.")
    return pngs


def _export_gamma_secondary(
    gamma_id: str,
    export_as: str,
    api_key: str,
    out_path: str,
) -> str | None:
    """Trigger secondary PDF or PPTX export via POST /v1.0/gammas/{gammaId}/export."""
    if not gamma_id:
        return None
    resp = requests.post(
        f"{GAMMA_API_BASE}/gammas/{gamma_id}/export",
        json={"exportAs": export_as},
        headers=_gamma_headers(api_key),
        timeout=30,
    )
    if resp.status_code not in (200, 201, 202):
        print(f"WARNING: Gamma secondary {export_as} export failed ({resp.status_code}): {resp.text}")
        return None
    export_id = resp.json().get("exportId") or resp.json().get("id")
    if not export_id:
        print(f"WARNING: Gamma {export_as} export response missing exportId.")
        return None

    result = _poll_gamma_job(
        f"{GAMMA_API_BASE}/exports/{export_id}",
        api_key,
        f"{export_as}-export",
    )
    export_url = result.get("exportUrl") or result.get("url")
    if not export_url:
        print(f"WARNING: Gamma {export_as} export completed without exportUrl.")
        return None
    return _download_binary(export_url, out_path, export_as)


def _extract_pptx_slide_texts(pptx_path: str) -> list[str]:
    """Extract speaker notes (or fallback slide body text) per slide using python-pptx."""
    from pptx import Presentation

    prs = Presentation(pptx_path)
    texts: list[str] = []
    for slide in prs.slides:
        note_text = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            note_text = slide.notes_slide.notes_text_frame.text.strip()
        if not note_text:
            parts = []
            for shape in slide.shapes:
                if shape.has_text_frame:
                    t = shape.text_frame.text.strip()
                    if t:
                        parts.append(t)
            note_text = ". ".join(parts)
        texts.append(note_text)
    return texts


def _prepare_course_watermark(
    brand_logo_url: str,
    brand_display_name: str,
    out_png: str,
) -> str | None:
    """Download logo or render text watermark at ~110px width and ~0.35 opacity for bottom-right overlay."""
    from PIL import Image, ImageDraw, ImageFont

    os.makedirs(os.path.dirname(os.path.abspath(out_png)), exist_ok=True)
    url = (brand_logo_url or "").strip()
    if url.startswith(("http://", "https://")):
        try:
            raw_p = f"{out_png}.raw"
            resp = requests.get(url, timeout=15, stream=True)
            if resp.status_code == 200:
                with open(raw_p, "wb") as fh:
                    for ch in resp.iter_content(chunk_size=32768):
                        if ch:
                            fh.write(ch)
                img = Image.open(raw_p).convert("RGBA")
                w, h = img.size
                if w > 0 and h > 0:
                    new_w = 110
                    new_h = max(16, int(round(h * (new_w / float(w)))))
                    img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
                    r, g, b, a = img.split()
                    a = a.point(lambda px: int(px * 0.35))
                    Image.merge("RGBA", (r, g, b, a)).save(out_png, "PNG")
                    return out_png
        except Exception as exc:
            print(f"Course watermark logo skipped ({exc}); checking text fallback.")

    name = (brand_display_name or "").strip()
    if name:
        img = Image.new("RGBA", (220, 42), (15, 23, 42, 90))
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default()
        for fp in (
            "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ):
            if os.path.isfile(fp):
                font = ImageFont.truetype(fp, 18)
                break
        draw.text((14, 10), name[:20], fill=(255, 255, 255, 95), font=font)
        img.save(out_png, "PNG")
        return out_png
    return None


def _compile_stillimage_mp4(
    png_paths: list[str],
    wav_paths: list[str],
    durations: list[float],
    out_mp4: str,
    width: int = 1920,
    height: int = 1080,
    watermark_png: str | None = None,
) -> str:
    """Compile slide PNGs + narration WAVs into 30fps H.264 MP4 with tail padding, apad/fade & watermark."""
    if not png_paths:
        raise RuntimeError("No slide PNGs available for MP4 compilation.")

    n = min(len(png_paths), len(wav_paths))
    png_paths = png_paths[:n]
    wav_paths = wav_paths[:n]
    audio_durs = [max(1.0, get_audio_duration(w)) for w in wav_paths]
    fade_d = 0.4
    # Pad every slide (+0.35s) and final takeaway slide (+1.0s), plus xfade overlap
    durations = [
        round(audio_durs[i] + (1.0 if i == n - 1 else 0.35 + (fade_d if n > 1 else 0.0)), 3)
        for i in range(n)
    ]

    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    has_wm = bool(watermark_png and os.path.isfile(watermark_png))

    if n == 1:
        total_v = durations[0]
        fade_st = max(0.2, audio_durs[0] + 0.30)
        vf = f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,fps=30,format=yuv420p"
        cmd = ["ffmpeg", "-loop", "1", "-t", f"{total_v:.3f}", "-i", png_paths[0], "-i", wav_paths[0]]
        if has_wm:
            cmd.extend(["-i", watermark_png])
            vf += "[vbase];[vbase][2:v]overlay=W-w-24:H-h-24,format=yuv420p[vout]"
        else:
            vf += "[vout]"
        af = f"[1:a]aresample=44100,apad=pad_dur=0.6,afade=t=out:st={fade_st:.3f}:d=0.30,loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
        cmd.extend([
            "-filter_complex", f"{vf};{af}",
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-tune", "stillimage", "-preset", "medium", "-crf", "24", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-t", f"{total_v:.3f}", "-y", out_mp4,
        ])
        subprocess.run(cmd, check=True)
        return out_mp4

    cmd: list[str] = ["ffmpeg"]
    for i in range(n):
        cmd.extend(["-loop", "1", "-t", f"{durations[i]:.3f}", "-i", png_paths[i]])
    for i in range(n):
        cmd.extend(["-i", wav_paths[i]])
    if has_wm:
        cmd.extend(["-i", watermark_png])

    filter_parts: list[str] = []
    for i in range(n):
        filter_parts.append(
            f"[{i}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,fps=30,format=yuv420p,setsar=1[v{i}]"
        )

    prev_v = "v0"
    offset = max(0.2, durations[0] - fade_d)
    for i in range(1, n):
        out_v = "vfinal" if (i == n - 1 and has_wm) else ("vout" if i == n - 1 else f"vx{i}")
        filter_parts.append(
            f"[{prev_v}][v{i}]xfade=transition=fade:duration={fade_d:.2f}:offset={offset:.3f}[{out_v}]"
        )
        prev_v = out_v
        if i < n - 1:
            offset += max(0.2, durations[i] - fade_d)

    if has_wm:
        wm_idx = 2 * n
        filter_parts.append(f"[{prev_v}][{wm_idx}:v]overlay=W-w-24:H-h-24,format=yuv420p[vout]")
        prev_v = "vout"

    # Pad 0.2s breath between slides, apad=0.6s + 0.3s fade-out at end
    audio_inputs = "".join(f"[{n + i}:a]aresample=44100,apad=pad_dur=0.20,atrim=0:{audio_durs[i] + 0.20:.3f}[a{i}];" for i in range(n))
    audio_concat = "".join(f"[a{i}]" for i in range(n))
    total_aud_est = sum(audio_durs) + 0.20 * n
    fade_st = max(0.3, total_aud_est + 0.25)
    filter_parts.append(
        f"{audio_inputs}{audio_concat}concat=n={n}:v=0:a=1,apad=pad_dur=0.6,afade=t=out:st={fade_st:.3f}:d=0.30,loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
    )

    total_video_dur = sum(durations) - (n - 1) * fade_d
    cmd.extend(
        [
            "-filter_complex", ";".join(filter_parts),
            "-map", f"[{prev_v}]", "-map", "[aout]",
            "-c:v", "libx264", "-tune", "stillimage", "-preset", "medium", "-crf", "24", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-t", f"{total_video_dur:.3f}", "-y", out_mp4,
        ]
    )
    subprocess.run(cmd, check=True)
    return out_mp4


def _upload_artifact(
    local_path: str,
    object_subpath: str,
    content_type: str,
    tenant_id: str = "default",
    job_id: str = "gamma_job",
) -> str:
    """Upload an artifact via Next.js signed-upload-url (primary) or SUPABASE_SERVICE_KEY (fallback)."""
    scripts_dir = os.path.join(REPO_ROOT, "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from upload_to_supabase import upload_single_file

    supabase_url = (os.environ.get("SUPABASE_URL") or "").rstrip("/")
    supabase_key = (
        os.environ.get("SUPABASE_SERVICE_KEY")
        or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or ""
    ).strip()
    bucket = (os.environ.get("SUPABASE_STORAGE_BUCKET") or "media").strip() or "media"
    return upload_single_file(
        file_path=local_path,
        job_id=job_id,
        supabase_url=supabase_url,
        supabase_key=supabase_key,
        bucket=bucket,
        content_type=content_type,
        object_key=object_subpath,
        tenant_id=tenant_id,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Gamma Public API v1.0 Course & Carousel Engine")
    parser.add_argument("--payload", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--result-out", default=os.path.join(WORK_DIR, "upload_result.json"))
    args = parser.parse_args()

    os.makedirs(WORK_DIR, exist_ok=True)
    gamma_dir = os.path.join(WORK_DIR, "gamma")
    os.makedirs(gamma_dir, exist_ok=True)

    with open(args.payload, "r", encoding="utf-8") as f:
        raw = json.load(f)
    from engine.job_config import hydrate_payload_from_job_config
    raw = hydrate_payload_from_job_config(raw if isinstance(raw, dict) else {})
    data = raw.get("client_payload") if isinstance(raw.get("client_payload"), dict) else raw
    if isinstance(data.get("script_data"), dict):
        data = {**data, **data["script_data"]}

    from engine.gamma_deck import resolve_gamma_api_key

    job_id = str(data.get("job_id") or os.environ.get("JOB_ID") or "gamma_job").strip()
    job_token = str(os.environ.get("JOB_TOKEN") or data.get("job_token") or "").strip()
    if job_token and not os.environ.get("JOB_TOKEN"):
        os.environ["JOB_TOKEN"] = job_token
    gamma_api_key = resolve_gamma_api_key(data)
    if not gamma_api_key:
        raise RuntimeError("GAMMA_API_KEY is missing from environment, job-config, and payload.")

    render_mode = str(data.get("render_mode") or "gamma_course").strip().lower()
    gamma_mode = str(
        data.get("gamma_mode")
        or ("social_carousel" if render_mode == "gamma_carousel" else "script_locked_course")
    ).strip().lower()

    title = str(data.get("title") or "Course Presentation").strip()
    theme_id = str(data.get("theme_id") or "").strip()
    raw_language = str(data.get("language") or "en-IN").strip()
    gamma_lang, lang_label, language = _resolve_gamma_and_tts_lang(raw_language)
    lang_rule = (
        f"Write 100% of slide headings, bullets, examples, and labels strictly in {lang_label} ({gamma_lang}). "
        f"Use clean, minimalist editorial illustrations or photography with NO embedded text or gibberish labels "
        f"inside images; keep all data in clean tables/cards instead of tiny narrow chevron bars."
    )
    speaker = data.get("speaker")
    image_source = str(data.get("imageSource") or data.get("image_source") or "pexels").strip()
    gamma_image_options = _build_gamma_image_options(image_source)
    export_study_pdf = bool(data.get("export_study_pdf", True))
    export_pptx = bool(data.get("export_pptx", False))
    sarvam_api_key = os.environ.get("SARVAM_API_KEY", "").strip()

    slides = data.get("slides") or []
    gen_result: dict = {}

    if gamma_mode == "gamma_first_draft":
        req_body: dict = {
            "prompt": str(data.get("prompt") or title),
            "format": "presentation",
            "numCards": int(data.get("numCards") or data.get("num_cards") or 8),
            "exportAs": "png",
        }
        if theme_id:
            req_body["themeId"] = theme_id
        resp = requests.post(
            f"{GAMMA_API_BASE}/agent/generations",
            json=req_body,
            headers=_gamma_headers(gamma_api_key),
            timeout=30,
        )
        if resp.status_code not in (200, 201, 202):
            raise RuntimeError(f"Gamma agent generation failed ({resp.status_code}): {resp.text}")
        gen_id = resp.json().get("generationId") or resp.json().get("id")
        gen_result = _poll_gamma_job(f"{GAMMA_API_BASE}/agent/generations/{gen_id}", gamma_api_key, "agent-generation")

    elif gamma_mode == "social_carousel":
        dimensions = str(data.get("dimensions") or "4x5").strip()
        if slides:
            input_text = "\n---\n".join(str(s.get("slide_markdown") or "") for s in slides)
        else:
            input_text = str(data.get("prompt") or title)
        req_body = {
            "inputText": input_text,
            "title": title,
            "textMode": "preserve",
            "cardSplit": "inputTextBreaks",
            "format": "social",
            "cardOptions": {"dimensions": dimensions},
            "textOptions": {"language": gamma_lang},
            "imageOptions": gamma_image_options,
            "additionalInstructions": lang_rule,
            "exportAs": "png",
        }
        if theme_id:
            req_body["themeId"] = theme_id
        resp = requests.post(
            f"{GAMMA_API_BASE}/generations",
            json=req_body,
            headers=_gamma_headers(gamma_api_key),
            timeout=30,
        )
        if resp.status_code not in (200, 201, 202):
            raise RuntimeError(f"Gamma social carousel failed ({resp.status_code}): {resp.text}")
        gen_id = resp.json().get("generationId") or resp.json().get("id")
        gen_result = _poll_gamma_job(f"{GAMMA_API_BASE}/generations/{gen_id}", gamma_api_key, "social-carousel")

    else:
        # script_locked_course
        input_text = "\n---\n".join(str(s.get("slide_markdown") or "") for s in slides)
        if not input_text.strip():
            input_text = str(data.get("prompt") or title)
        req_body = {
            "inputText": input_text,
            "title": title,
            "textMode": "preserve",
            "cardSplit": "inputTextBreaks",
            "format": "presentation",
            "cardOptions": {"dimensions": "16x9"},
            "textOptions": {"language": gamma_lang},
            "imageOptions": gamma_image_options,
            "additionalInstructions": lang_rule,
            "exportAs": "png",
        }
        if theme_id:
            req_body["themeId"] = theme_id
        resp = requests.post(
            f"{GAMMA_API_BASE}/generations",
            json=req_body,
            headers=_gamma_headers(gamma_api_key),
            timeout=30,
        )
        if resp.status_code not in (200, 201, 202):
            raise RuntimeError(f"Gamma generation failed ({resp.status_code}): {resp.text}")
        gen_id = resp.json().get("generationId") or resp.json().get("id")
        gen_result = _poll_gamma_job(f"{GAMMA_API_BASE}/generations/{gen_id}", gamma_api_key, "generation")

    gamma_id = gen_result.get("gammaId") or gen_result.get("id") or ""
    gamma_url = gen_result.get("gammaUrl") or gen_result.get("webUrl") or ""
    credits_used = (gen_result.get("credits") or {}).get("deducted") or gen_result.get("creditsUsed")
    export_url = gen_result.get("exportUrl") or gen_result.get("url")
    if not export_url:
        raise RuntimeError("Gamma generation completed without exportUrl.")

    png_zip = _download_binary(export_url, os.path.join(gamma_dir, "slides_png.zip"), "png-zip")
    png_paths = _extract_sorted_pngs(png_zip, os.path.join(gamma_dir, "pngs"))

    result_payload: dict = {
        "gamma_id": gamma_id,
        "gamma_url": gamma_url,
        "gamma_credits_used": credits_used,
        "carousel_urls": [],
    }

    if gamma_mode == "social_carousel":
        carousel_urls: list[str] = []
        for idx, p in enumerate(png_paths, start=1):
            subpath = f"{job_id}/carousel/slide_{idx:02d}.png"
            carousel_urls.append(_upload_artifact(p, subpath, "image/png"))
        result_payload["carousel_urls"] = carousel_urls
        if carousel_urls:
            result_payload["video_url"] = carousel_urls[0]

        if data.get("also_render_reel_slideshow"):
            wavs = []
            durs = []
            for idx in range(len(png_paths)):
                w_p = os.path.join(gamma_dir, f"carousel_aud_{idx}.wav")
                create_silence_wav(w_p, 2.5)
                wavs.append(w_p)
                durs.append(2.5)
            _compile_stillimage_mp4(png_paths, wavs, durs, args.output, width=1080, height=1920)
            mp4_url = _upload_artifact(args.output, f"{job_id}/final.mp4", "video/mp4")
            result_payload["video_url"] = mp4_url
            result_payload["supabase_url"] = mp4_url

    else:
        # Course video modes: script_locked_course or gamma_first_draft
        local_pptx = os.path.join(WORK_DIR, "slides.pptx")
        pptx_downloaded: str | None = None
        if gamma_mode == "gamma_first_draft" or export_pptx:
            pptx_downloaded = _export_gamma_secondary(gamma_id, "pptx", gamma_api_key, local_pptx)

        if gamma_mode == "gamma_first_draft":
            if pptx_downloaded and os.path.isfile(pptx_downloaded):
                narrations = _extract_pptx_slide_texts(pptx_downloaded)
            else:
                narrations = [f"Slide {i + 1}" for i in range(len(png_paths))]
        else:
            narrations = [str(s.get("narration_text") or "").strip() for s in slides]
            if len(narrations) < len(png_paths):
                narrations.extend([""] * (len(png_paths) - len(narrations)))

        bk = data.get("brand_kit") if isinstance(data.get("brand_kit"), dict) else {}
        wm_url = str(data.get("brandLogoUrl") or data.get("watermarkUrl") or bk.get("logo_url") or "").strip()
        wm_name = str(data.get("brandDisplayName") or bk.get("brand_name") or "").strip()
        wm_png = _prepare_course_watermark(wm_url, wm_name, os.path.join(gamma_dir, "course_wm.png"))

        wav_paths: list[str] = []
        durations: list[float] = []
        for idx in range(len(png_paths)):
            txt = narrations[idx] if idx < len(narrations) else ""
            wav_p = os.path.join(gamma_dir, f"slide_{idx:02d}.wav")
            if txt:
                try:
                    from engine.telemetry import telemetry_stage
                    _tts_ctx = telemetry_stage("tts_ms", WORK_DIR)
                except Exception:
                    from contextlib import nullcontext
                    _tts_ctx = nullcontext()
                with _tts_ctx:
                    _, dur = synthesize_chapter_audio(
                        text=txt,
                        output_path=wav_p,
                        language=language,
                        voice_provider=(data.get("tts_provider") or os.environ.get("TTS_PROVIDER") or "edge-tts"),
                        voice_id=speaker,
                        sarvam_api_key=sarvam_api_key,
                    )
            else:
                create_silence_wav(wav_p, 3.0)
                dur = get_audio_duration(wav_p)
            wav_paths.append(wav_p)
            durations.append(dur)

        try:
            from engine.telemetry import get_render_report, inc_usage, telemetry_stage
            inc_usage("gamma_decks", 1, WORK_DIR)
            with telemetry_stage("render_ms", WORK_DIR):
                _compile_stillimage_mp4(png_paths, wav_paths, durations, args.output, width=1920, height=1080, watermark_png=wm_png)
            with telemetry_stage("upload_ms", WORK_DIR):
                mp4_url = _upload_artifact(args.output, f"{job_id}/final.mp4", "video/mp4")
        except Exception:
            _compile_stillimage_mp4(png_paths, wav_paths, durations, args.output, width=1920, height=1080, watermark_png=wm_png)
            mp4_url = _upload_artifact(args.output, f"{job_id}/final.mp4", "video/mp4")
        result_payload["video_url"] = mp4_url
        result_payload["supabase_url"] = mp4_url

        if export_study_pdf and gamma_id:
            local_pdf = os.path.join(WORK_DIR, "study_notes.pdf")
            if _export_gamma_secondary(gamma_id, "pdf", gamma_api_key, local_pdf):
                result_payload["study_pdf_url"] = _upload_artifact(
                    local_pdf, f"{job_id}/study_notes.pdf", "application/pdf"
                )

        if pptx_downloaded and os.path.isfile(pptx_downloaded):
            result_payload["pptx_url"] = _upload_artifact(
                pptx_downloaded,
                f"{job_id}/slides.pptx",
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )

    try:
        from engine.telemetry import get_render_report
        result_payload["render_report"] = get_render_report(WORK_DIR, args.output)
    except Exception:
        pass
    with open(args.result_out, "w", encoding="utf-8") as rf:
        json.dump(result_payload, rf, indent=2, ensure_ascii=False)
    print(f"Wrote Gamma upload result manifest -> {args.result_out}")


if __name__ == "__main__":
    main()
