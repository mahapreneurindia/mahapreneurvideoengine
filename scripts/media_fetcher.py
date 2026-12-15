"""Scene-by-scene dynamic Pixabay (primary) & Pexels (fallback) B-roll fetcher with procedural fallback."""

import math
import os
import subprocess
import sys

import requests
import skia

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from engine.pixabay_client import (
    resolve_pixabay_api_key,
    search_pixabay_images,
    search_pixabay_videos,
    select_best_pixabay_video_url,
)

PEXELS_VIDEO_API = "https://api.pexels.com/videos/search"
PEXELS_PHOTO_API = "https://api.pexels.com/v1/search"
USER_AGENT = "MahapreneurVideoEngine/1.0 (contact@mahapreneur.in)"

from engine.broll_providers import (
    generate_gemini_scene_still,
    search_coverr_videos,
    search_openverse_images,
    search_unsplash_photos,
    search_wikimedia_media,
)


def build_pexels_query(scene: dict, fallback_title: str = "") -> str:
    """Derive a concise English visual search query from scene metadata."""
    for key in ("visual_cue", "image_prompt", "wiki_image_search", "image_search", "keyword"):
        val = str(scene.get(key) or "").strip()
        if val and val.isascii():
            return " ".join(val.split()[:4])

    blob = " ".join(
        str(scene.get(k) or "") for k in ("scene", "heading", "marathi_narration")
    ).lower()
    blob = f"{blob} {fallback_title.lower()}"

    if any(k in blob for k in ("farm", "dairy", "cow", "milk", "शेत", "दूध", "गाय", "कृषी")):
        return "indian agriculture farm"
    if any(k in blob for k in ("scheme", "govt", "subsidy", "gr", "योजना", "शासन", "अर्ज")):
        return "government building documents"
    if any(k in blob for k in ("loan", "business", "office", "startup", "व्यवसाय", "उद्योग", "कर्ज")):
        return "small business office"
    return "indian entrepreneur business"


def _download_stream(url: str, out_path: str) -> str | None:
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=45, stream=True)
        resp.raise_for_status()
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    fh.write(chunk)
        return out_path
    except Exception as exc:
        print(f"WARNING: Pexels media download failed: {exc}")
        return None


def _normalize_video_broll(src_mp4: str, dst_mp4: str, width: int, height: int, duration: float) -> str:
    """Scale, center-crop, loop/trim B-roll to exact WxH at 30fps matching duration."""
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},fps=30,format=yuv420p"
    )
    proc = subprocess.run(
        [
            "ffmpeg",
            "-stream_loop", "-1",
            "-i", src_mp4,
            "-t", f"{max(0.5, duration):.3f}",
            "-vf", vf,
            "-an",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "24",
            "-pix_fmt", "yuv420p",
            "-y",
            dst_mp4,
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg _normalize_video_broll failed: {proc.stderr[-400:]}")
    return dst_mp4


def _ken_burns_photo_broll(src_img: str, dst_mp4: str, width: int, height: int, duration: float) -> str:
    """Apply smooth FFmpeg Ken Burns zoompan to a still Pexels photo."""
    frames = max(15, int(round(duration * 30)))
    vf = (
        f"scale={int(width * 1.25)}:{int(height * 1.25)}:force_original_aspect_ratio=increase,"
        f"crop={int(width * 1.25)}:{int(height * 1.25)},"
        f"zoompan=z='min(zoom+0.0012,1.18)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps=30,"
        f"format=yuv420p"
    )
    proc = subprocess.run(
        [
            "ffmpeg",
            "-i", src_img,
            "-vf", vf,
            "-t", f"{max(0.5, duration):.3f}",
            "-an",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "24",
            "-pix_fmt", "yuv420p",
            "-y",
            dst_mp4,
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg _ken_burns_photo_broll failed: {proc.stderr[-400:]}")
    return dst_mp4


def _procedural_motion_broll(
    dst_mp4: str,
    width: int,
    height: int,
    duration: float,
    theme: dict,
    seed: int = 0,
    brand_kit: dict | None = None,
) -> str:
    """Generate a dynamic animated procedural gradient + subtle geometric motion background."""
    total_frames = max(15, int(round(duration * 30)))
    info = skia.ImageInfo.Make(width, height, skia.kRGBA_8888_ColorType, skia.kPremul_AlphaType)
    surface = skia.Surface.MakeRaster(info)

    proc_log = f"{dst_mp4}.ffmpeg.log"
    err_fh = open(proc_log, "wb")
    proc = subprocess.Popen(
        [
            "ffmpeg",
            "-f", "rawvideo",
            "-pix_fmt", "rgba",
            "-s", f"{width}x{height}",
            "-r", "30",
            "-i", "-",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "24",
            "-pix_fmt", "yuv420p",
            "-y",
            dst_mp4,
        ],
        stdin=subprocess.PIPE,
        stderr=err_fh,
    )
    assert proc.stdin is not None

    bg_top = theme.get("bg_top", (15, 23, 42))
    bg_bottom = theme.get("bg_bottom", (2, 6, 23))
    accent = theme.get("accent", (245, 158, 11))
    if isinstance(brand_kit, dict):
        for bk_key, dst_key in (("primary_hex", "bg_top"), ("accent_hex", "accent")):
            hx = str(brand_kit.get(bk_key) or "").strip().lstrip("#")
            if len(hx) == 6:
                try:
                    rgb = (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
                    if dst_key == "bg_top":
                        bg_top = rgb
                    else:
                        accent = rgb
                except ValueError:
                    pass

    try:
        for f_idx in range(total_frames):
            t = f_idx / max(1, total_frames - 1)
            canvas = surface.getCanvas()
            shift = math.sin(t * math.pi + seed) * 140.0
            bg = skia.Paint(
                Shader=skia.GradientShader.MakeLinear(
                    points=[(0, shift), (width, height - shift)],
                    colors=[skia.ColorSetRGB(*bg_top), skia.ColorSetRGB(*bg_bottom)],
                )
            )
            canvas.drawRect(skia.Rect.MakeWH(width, height), bg)

            # Subtle animated geometric rings & diagonal lines
            ring_paint = skia.Paint(
                Color=skia.ColorSetARGB(32, *accent),
                Style=skia.Paint.kStroke_Style,
                StrokeWidth=3.0,
                AntiAlias=True,
            )
            for k in range(3):
                cx = width * (0.25 + 0.25 * k) + math.cos(t * 2.0 + k + seed) * 45.0
                cy = height * (0.35 + 0.12 * k) + math.sin(t * 2.0 + k) * 35.0
                r = 160.0 + k * 90.0 + math.sin(t * 3.0 + k) * 18.0
                canvas.drawCircle(cx, cy, r, ring_paint)

            proc.stdin.write(surface.toarray().tobytes())
        proc.stdin.close()
        rc = proc.wait()
        err_fh.close()
        if rc != 0:
            err_txt = ""
            if os.path.isfile(proc_log):
                with open(proc_log, "r", encoding="utf-8", errors="replace") as ef:
                    err_txt = ef.read()[-500:]
            raise RuntimeError(f"Procedural motion B-roll FFmpeg failed (rc={rc}): {err_txt}")
        if os.path.isfile(proc_log):
            try:
                os.remove(proc_log)
            except OSError:
                pass
    except Exception:
        try:
            err_fh.close()
        except Exception:
            pass
        proc.kill()
        proc.wait()
        raise
    return dst_mp4


def fetch_scene_broll(
    index: int,
    scene: dict,
    width: int,
    height: int,
    duration: float,
    theme: dict,
    work_dir: str,
    used_ids: set[str],
    fallback_title: str = "",
    pixabay_api_key: str | None = None,
    pexels_api_key: str | None = None,
    brand_kit: dict | None = None,
    attributions_out: list[dict] | None = None,
) -> str:
    """Fetch B-roll: Coverr -> Wikimedia Commons -> Openverse -> Unsplash -> Gemini Still -> Procedural."""
    out_mp4 = os.path.join(work_dir, f"broll_{index}.mp4")
    coverr_key = (os.environ.get("COVERR_API_KEY") or "").strip()
    unsplash_key = (os.environ.get("UNSPLASH_ACCESS_KEY") or "").strip()
    gemini_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    pixabay_key = (pixabay_api_key or os.environ.get("PIXABAY_API_KEY") or "").strip()
    pexels_key = (pexels_api_key or os.environ.get("PEXELS_API_KEY") or "").strip()
    orientation = "portrait" if height > width else "landscape"
    pb_orientation = "vertical" if height > width else "horizontal"
    aspect_ratio = "9:16" if height > width else "16:9"
    query = build_pexels_query(scene, fallback_title)
    cache_dir = os.path.join(work_dir, "broll_cache")

    # Tier 1: Coverr Video API (optional COVERR_API_KEY)
    if coverr_key:
        try:
            for vid in search_coverr_videos(query, coverr_key, orientation=orientation, cache_dir=cache_dir):
                if vid["id"] in used_ids:
                    continue
                raw_mp4 = os.path.join(work_dir, f"coverr_raw_{index}.mp4")
                if _download_stream(vid["url"], raw_mp4):
                    used_ids.add(vid["id"])
                    print(f"Scene {index}: Coverr video '{query}' (id={vid['id']})")
                    return _normalize_video_broll(raw_mp4, out_mp4, width, height, duration)
        except Exception as exc:
            print(f"WARNING: Coverr search failed for '{query}': {exc}")

    # Tier 2: Wikimedia Commons Video & Image API (Zero-Key)
    try:
        for item in search_wikimedia_media(query, min_width=800, cache_dir=cache_dir):
            if item["id"] in used_ids:
                continue
            ext = ".webm" if "webm" in str(item.get("mime", "")) else (".mp4" if item["kind"] == "video" else ".jpg")
            raw_path = os.path.join(work_dir, f"wikimedia_raw_{index}{ext}")
            if _download_stream(item["url"], raw_path):
                used_ids.add(item["id"])
                if attributions_out is not None and item.get("needs_attribution") and item.get("attribution"):
                    attr = item["attribution"]
                    if not any(a.get("sourceUrl") == attr.get("sourceUrl") for a in attributions_out):
                        attributions_out.append(attr)
                print(f"Scene {index}: Wikimedia {item['kind']} '{query}' (id={item['id']}, license={item.get('license', '')})")
                if item["kind"] == "video":
                    return _normalize_video_broll(raw_path, out_mp4, width, height, duration)
                return _ken_burns_photo_broll(raw_path, out_mp4, width, height, duration)
    except Exception as exc:
        print(f"WARNING: Wikimedia Commons search failed for '{query}': {exc}")

    # Tier 3: Openverse Image API (Zero-Key)
    try:
        for item in search_openverse_images(query, min_width=800, cache_dir=cache_dir):
            if item["id"] in used_ids:
                continue
            raw_img = os.path.join(work_dir, f"openverse_img_{index}.jpg")
            if _download_stream(item["url"], raw_img):
                used_ids.add(item["id"])
                if attributions_out is not None and item.get("needs_attribution") and item.get("attribution"):
                    attr = item["attribution"]
                    if not any(a.get("sourceUrl") == attr.get("sourceUrl") for a in attributions_out):
                        attributions_out.append(attr)
                print(f"Scene {index}: Openverse photo '{query}' (id={item['id']}, license={item.get('license', '')})")
                return _ken_burns_photo_broll(raw_img, out_mp4, width, height, duration)
    except Exception as exc:
        print(f"WARNING: Openverse search failed for '{query}': {exc}")

    # Tier 4: Unsplash Image API (optional UNSPLASH_ACCESS_KEY)
    if unsplash_key:
        try:
            for item in search_unsplash_photos(query, unsplash_key, orientation=orientation, cache_dir=cache_dir):
                if item["id"] in used_ids:
                    continue
                raw_img = os.path.join(work_dir, f"unsplash_img_{index}.jpg")
                if _download_stream(item["url"], raw_img):
                    used_ids.add(item["id"])
                    print(f"Scene {index}: Unsplash photo '{query}' (id={item['id']})")
                    return _ken_burns_photo_broll(raw_img, out_mp4, width, height, duration)
        except Exception as exc:
            print(f"WARNING: Unsplash search failed for '{query}': {exc}")

    # Tier 5: Gemini Custom Scene Still + FFmpeg Ken Burns (optional GEMINI_API_KEY)
    if gemini_key:
        cue = str(scene.get("visual_cue") or query).strip()
        gem_img = os.path.join(work_dir, f"gemini_still_{index}.png")
        if generate_gemini_scene_still(cue, gemini_key, aspect_ratio=aspect_ratio, out_img=gem_img):
            try:
                from engine.telemetry import add_fallback
                add_fallback("gemini_broll_fallback")
            except Exception:
                pass
            print(f"Scene {index}: Gemini scene still Ken Burns '{cue}'")
            return _ken_burns_photo_broll(gem_img, out_mp4, width, height, duration)

    # Optional legacy hooks (PIXABAY_API_KEY / PEXELS_API_KEY) if explicitly supplied
    if pixabay_key:
        try:
            for vid in search_pixabay_videos(query, pixabay_key, orientation=pb_orientation, per_page=8):
                vid_id = f"pb_v_{vid.get('id')}"
                if vid_id in used_ids:
                    continue
                mp4_url = select_best_pixabay_video_url(vid, width, height)
                if not mp4_url:
                    continue
                raw_mp4 = os.path.join(work_dir, f"pixabay_raw_{index}.mp4")
                if _download_stream(mp4_url, raw_mp4):
                    used_ids.add(vid_id)
                    print(f"Scene {index}: Pixabay video '{query}' (id={vid_id})")
                    return _normalize_video_broll(raw_mp4, out_mp4, width, height, duration)
        except Exception as exc:
            print(f"WARNING: Pixabay video search failed for '{query}': {exc}")

        try:
            for ph in search_pixabay_images(query, pixabay_key, orientation=pb_orientation, per_page=8):
                ph_id = f"pb_p_{ph.get('id')}"
                if ph_id in used_ids:
                    continue
                img_url = str(ph.get("largeImageURL") or ph.get("webformatURL") or "").strip()
                if not img_url:
                    continue
                raw_img = os.path.join(work_dir, f"pixabay_img_{index}.jpg")
                if _download_stream(img_url, raw_img):
                    used_ids.add(ph_id)
                    print(f"Scene {index}: Pixabay photo '{query}' (id={ph_id})")
                    return _ken_burns_photo_broll(raw_img, out_mp4, width, height, duration)
        except Exception as exc:
            print(f"WARNING: Pixabay photo search failed for '{query}': {exc}")

    # 2. Secondary: Pexels Videos API -> Pexels Photos API
    if pexels_key:
        headers = {"Authorization": pexels_key, "User-Agent": USER_AGENT}
        # 1. Try Pexels Videos API
        try:
            resp = requests.get(
                PEXELS_VIDEO_API,
                params={"query": query, "orientation": orientation, "per_page": 8},
                headers=headers,
                timeout=15,
            )
            if resp.status_code == 200:
                for vid in resp.json().get("videos") or []:
                    vid_id = f"v_{vid.get('id')}"
                    if vid_id in used_ids:
                        continue
                    files = sorted(
                        [vf for vf in (vid.get("video_files") or []) if vf.get("file_type") == "video/mp4"],
                        key=lambda vf: abs((vf.get("width") or 0) - width),
                    )
                    if not files:
                        continue
                    raw_mp4 = os.path.join(work_dir, f"pexels_raw_{index}.mp4")
                    if _download_stream(files[0]["link"], raw_mp4):
                        used_ids.add(vid_id)
                        print(f"Scene {index}: Pexels video '{query}' (id={vid_id})")
                        return _normalize_video_broll(raw_mp4, out_mp4, width, height, duration)
        except Exception as exc:
            print(f"WARNING: Pexels video search failed for '{query}': {exc}")

        # 2. Fallback to Pexels Photos API + Ken Burns zoompan
        try:
            resp = requests.get(
                PEXELS_PHOTO_API,
                params={"query": query, "orientation": orientation, "per_page": 8},
                headers=headers,
                timeout=15,
            )
            if resp.status_code == 200:
                for ph in resp.json().get("photos") or []:
                    ph_id = f"p_{ph.get('id')}"
                    if ph_id in used_ids:
                        continue
                    src_url = (ph.get("src") or {}).get("large2x") or (ph.get("src") or {}).get("original")
                    if not src_url:
                        continue
                    raw_img = os.path.join(work_dir, f"pexels_img_{index}.jpg")
                    if _download_stream(src_url, raw_img):
                        used_ids.add(ph_id)
                        print(f"Scene {index}: Pexels photo Ken Burns '{query}' (id={ph_id})")
                        return _ken_burns_photo_broll(raw_img, out_mp4, width, height, duration)
        except Exception as exc:
            print(f"WARNING: Pexels photo search failed for '{query}': {exc}")

    print(f"Scene {index}: generating procedural {theme.get('name')} motion backdrop")
    return _procedural_motion_broll(out_mp4, width, height, duration, theme, seed=index, brand_kit=brand_kit)
