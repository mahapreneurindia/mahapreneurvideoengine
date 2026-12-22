"""Playwright Chromium live website snapshot capture with lazy-load scroll and caching."""

from __future__ import annotations

import base64
import os
from typing import Any
from urllib.parse import urlparse

_SNAPSHOT_CACHE: dict[tuple[str, str], dict[str, Any]] = {}

_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
)
_DESKTOP_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_COOKIE_SELECTORS = (
    "[role='dialog'] button[aria-label*='close' i]",
    "[class*='modal' i] button[aria-label*='close' i]",
    "[class*='popup' i] button[aria-label*='close' i]",
    "[aria-label*='close' i]",
    "button[class*='close' i]",
    "button:has-text('×')",
    "button:has-text('✕')",
    "button:has-text('X')",
    "button:has-text('Close')",
    "button:has-text('Skip')",
    "button:has-text('Accept')",
    "button:has-text('Accept All')",
    "button:has-text('I Agree')",
    "button:has-text('Got it')",
    "button:has-text('Allow')",
    "[aria-label*='accept' i]",
)


def pick_preferred_snapshot_url(*candidates: str) -> str:
    """Prefer a specific notice/article URL (non-root path/query) over a bare domain root."""
    valid = [str(u or "").strip() for u in candidates if str(u or "").strip().startswith(("http://", "https://"))]
    if not valid:
        return ""
    for u in valid:
        p = urlparse(u)
        if (p.path and p.path.strip("/")) or p.query or p.fragment:
            return u
    return valid[0]


def _dismiss_popups(page: Any, target_language: str = "en") -> None:
    """Dismiss language-chooser modals, cookie banners, and blocking full-viewport overlays."""
    lang_short = str(target_language or "en").split("-")[0].strip().lower()
    lang_btn_map = {
        "en": ("English", "ENG", "Continue in English"),
        "hi": ("हिन्दी", "हिंदी", "Hindi"),
        "mr": ("मराठी", "Marathi"),
    }
    preferred_labels = lang_btn_map.get(lang_short, ("English",))

    # 1. Detect and click language-selection modals (common on Indian govt portals)
    try:
        has_lang_modal = page.evaluate(
            """() => {
                const txt = (document.body ? document.body.innerText : '').toLowerCase();
                return txt.includes('preferred language') || txt.includes('select language') || txt.includes('choose language') || txt.includes('भाषा चुनें');
            }"""
        )
        if has_lang_modal:
            for lbl in preferred_labels:
                for sel in (
                    f"[role='dialog'] button:has-text('{lbl}')",
                    f"[role='dialog'] a:has-text('{lbl}')",
                    f"[class*='modal' i] button:has-text('{lbl}')",
                    f"[class*='modal' i] a:has-text('{lbl}')",
                    f"button:has-text('{lbl}')",
                    f"a:has-text('{lbl}')",
                ):
                    try:
                        loc = page.locator(sel).first
                        if loc.is_visible(timeout=250):
                            loc.click(timeout=500)
                            page.wait_for_timeout(350)
                            break
                    except Exception:
                        continue
    except Exception:
        pass

    try:
        page.keyboard.press("Escape")
    except Exception:
        pass
    for sel in _COOKIE_SELECTORS:
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=200):
                loc.click(timeout=400)
                page.wait_for_timeout(150)
                break
        except Exception:
            continue

    # 2. Remove any remaining blocking fixed/modal backdrop covering >45% of the viewport,
    #    and hide small floating corner chatbot / launcher widgets before snapping.
    try:
        page.evaluate(
            """() => {
                const vw = window.innerWidth || 1080;
                const vh = window.innerHeight || 900;
                document.querySelectorAll('[role="dialog"], .modal, .modal-backdrop, [class*="modal" i], [class*="overlay" i], [class*="popup" i]').forEach((el) => {
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden') return;
                    const r = el.getBoundingClientRect();
                    if (st.position === 'fixed' && r.width >= vw * 0.45 && r.height >= vh * 0.45) {
                        el.remove();
                    }
                });
                const chatRe = /(chat|bot|whatsapp|vaani|vani|assist|helpdesk|feedback|cookie|launcher|widget|float)/i;
                document.querySelectorAll('body *').forEach((el) => {
                    const st = window.getComputedStyle(el);
                    if (!st || st.display === 'none' || st.visibility === 'hidden') return;
                    if (st.position !== 'fixed' && st.position !== 'sticky') return;
                    const r = el.getBoundingClientRect();
                    if (r.width <= 0 || r.height <= 0) return;
                    const z = parseInt(st.zIndex, 10) || 0;
                    const meta = [el.id || '', typeof el.className === 'string' ? el.className : '', el.getAttribute('aria-label') || '', el.getAttribute('title') || ''].join(' ');
                    const isCornerBubble = r.width <= 260 && r.height <= 260 && (r.right >= vw - 180 || r.left <= 180) && r.bottom >= vh - 260;
                    if ((isCornerBubble && z >= 20) || (chatRe.test(meta) && r.width <= 420 && r.height <= 420 && z >= 10)) {
                        el.style.setProperty('display', 'none', 'important');
                        el.style.setProperty('visibility', 'hidden', 'important');
                    }
                });
                if (document.body) document.body.style.overflow = 'auto';
                if (document.documentElement) document.documentElement.style.overflow = 'auto';
            }"""
        )
    except Exception:
        pass


def compute_fit_table_scale(scroll_width: int, viewport_width: int) -> float:
    """Compute gentle fit-width scale (0.60–1.00) when desktop portal tables overflow horizontally."""
    try:
        sw = int(scroll_width or 0)
        vw = int(viewport_width or 0)
    except (TypeError, ValueError):
        return 1.0
    if vw <= 0 or sw <= vw + 24:
        return 1.0
    return round(max(0.60, min(1.0, vw / float(sw))), 3)


def capture_website_snapshot(
    url: str,
    out_path: str,
    aspect_ratio: str = "16:9",
    timeout_ms: int = 20000,
    language: str = "en-IN",
) -> dict[str, Any] | None:
    """Capture a 2x Retina desktop/mobile PNG screenshot of `url` via headless Chromium."""
    clean_url = (url or "").strip()
    parsed = urlparse(clean_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None

    ar_norm = "9:16" if str(aspect_ratio).strip() == "9:16" else "16:9"
    cache_key = (clean_url, ar_norm)
    cached = _SNAPSHOT_CACHE.get(cache_key)
    if cached and os.path.isfile(str(cached.get("image_path") or "")) and os.path.getsize(cached["image_path"]) > 0:
        return dict(cached)

    is_mobile = ar_norm == "9:16"
    vw, vh = (430, 932) if is_mobile else (1440, 900)
    # Keep captures focused around header + updates (~1.8x-2.2x mockup viewport height, never 5000px dumps)
    max_cap_h = int(round(max(vh, vw * 2.25))) if is_mobile else int(round(vw * 1.35))
    ua = _MOBILE_UA if is_mobile else _DESKTOP_UA

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                ],
            )
            try:
                context = browser.new_context(
                    viewport={"width": vw, "height": vh},
                    device_scale_factor=2,
                    user_agent=ua,
                    is_mobile=is_mobile,
                    has_touch=is_mobile,
                )
                page = context.new_page()
                try:
                    goto_resp = page.goto(clean_url, wait_until="networkidle", timeout=min(10000, timeout_ms))
                except Exception:
                    goto_resp = page.goto(clean_url, wait_until="domcontentloaded", timeout=timeout_ms)
                if goto_resp is not None and goto_resp.status >= 400:
                    print(f"[WebsiteSnapshot] Failed for {clean_url} (status_code={goto_resp.status}); falling back to SVG.", flush=True)
                    return None

                _dismiss_popups(page, target_language=language)

                # On bare domain roots, jump directly to a visible News / Updates / Tenders / Announcements section
                # before snapping, skipping hero carousels, icon tiles, and minister/leader portrait galleries.
                clip_y = 0
                is_bare_root = not (parsed.path and parsed.path.strip("/")) and not parsed.query
                if is_bare_root:
                    try:
                        found_y = page.evaluate(
                            """() => {
                                const kws = ['news & events', 'news and events', 'news & highlights', 'news and highlights', 'latest updates', "what's new", 'notifications', 'orders', 'circulars', 'tenders', 'announcements', 'news'];
                                const els = Array.from(document.querySelectorAll('h1, h2, h3, h4, section, div[class*="news" i], div[class*="update" i], div[class*="tender" i], div[class*="highlight" i]'));
                                for (const el of els) {
                                    const t = (el.innerText || '').trim().toLowerCase();
                                    if (t.length > 3 && t.length < 90 && kws.some(k => t.includes(k))) {
                                        const rect = el.getBoundingClientRect();
                                        if (rect.width > 80 && rect.height > 10) {
                                            const absY = Math.max(0, Math.round(rect.top + window.scrollY - 24));
                                            window.scrollTo(0, absY);
                                            return absY;
                                        }
                                    }
                                }
                                return 0;
                            }"""
                        )
                        if isinstance(found_y, (int, float)) and found_y > 0:
                            clip_y = int(found_y)
                            page.wait_for_timeout(450)
                            _dismiss_popups(page, target_language=language)
                    except Exception:
                        clip_y = 0

                if clip_y == 0:
                    # Smooth scroll down and back up to trigger lazy-loaded images
                    page.evaluate(
                        """async () => {
                            const h = Math.min(document.body.scrollHeight || 1800, 2600);
                            for (let y = 0; y <= h; y += 350) {
                                window.scrollTo(0, y);
                                await new Promise(r => setTimeout(r, 90));
                            }
                            window.scrollTo(0, 0);
                        }"""
                    )
                    page.wait_for_timeout(900)
                    _dismiss_popups(page, target_language=language)

                # Fit horizontally overflowing desktop portal tables cleanly inside viewport width
                if not is_mobile:
                    try:
                        scroll_w = int(page.evaluate("() => Math.max(document.documentElement.scrollWidth || 0, document.body.scrollWidth || 0)") or vw)
                        fit_scale = compute_fit_table_scale(scroll_w, vw)
                        if fit_scale < 0.99:
                            page.evaluate(
                                f"""() => {{
                                    document.documentElement.style.overflowX = 'hidden';
                                    document.body.style.overflowX = 'hidden';
                                    document.body.style.zoom = '{fit_scale:.3f}';
                                }}"""
                            )
                            page.wait_for_timeout(150)
                            print(f"[WebsiteSnapshot] Applied fit-width zoom={fit_scale:.3f} (scroll_w={scroll_w}, vw={vw})", flush=True)
                    except Exception:
                        pass

                scroll_h = int(page.evaluate("() => Math.max(document.body.scrollHeight || 0, document.documentElement.scrollHeight || 0)") or vh)
                if clip_y >= scroll_h - 100:
                    clip_y = 0
                cap_h = max(min(vh, max(1, scroll_h - clip_y)), min(max(1, scroll_h - clip_y), max_cap_h))
                page.screenshot(
                    path=out_path,
                    full_page=True,
                    clip={"x": 0, "y": clip_y, "width": vw, "height": cap_h},
                )
                title = (page.title() or "").strip()
            finally:
                browser.close()

        if os.path.isfile(out_path) and os.path.getsize(out_path) > 5120:
            try:
                from PIL import Image, ImageStat

                with Image.open(out_path) as im:
                    w_im, h_im = im.size
                    if w_im < 200 or h_im < 200:
                        print(f"[WebsiteSnapshot] Failed for {clean_url} (blank_image size={w_im}x{h_im}); falling back to SVG.", flush=True)
                        return None
                    stat = ImageStat.Stat(im.convert("RGB"))
                    if max(stat.stddev) < 2.5:
                        print(f"[WebsiteSnapshot] Failed for {clean_url} (blank_image uniform canvas); falling back to SVG.", flush=True)
                        return None
                raw_b = open(out_path, "rb").read()
                data_uri = f"data:image/png;base64,{base64.b64encode(raw_b).decode('ascii')}"
            except Exception as exc:
                print(f"[WebsiteSnapshot] Failed for {clean_url} (invalid_src {exc}); falling back to SVG.", flush=True)
                return None

            result = {
                "image_path": out_path,
                "image_data_uri": data_uri,
                "page_title": title,
                "domain": parsed.netloc,
                "img_width": int(w_im),
                "img_height": int(h_im),
                "image_height": int(h_im),
            }
            _SNAPSHOT_CACHE[cache_key] = result
            return dict(result)
        print(f"[WebsiteSnapshot] Failed for {clean_url} (blank_image bytes={os.path.getsize(out_path) if os.path.isfile(out_path) else 0}); falling back to SVG.", flush=True)
    except Exception as exc:
        reason = "timeout" if "timeout" in str(exc).lower() else str(exc)
        print(f"[WebsiteSnapshot] Failed for {clean_url} ({reason}); falling back to SVG.", flush=True)
    return None
