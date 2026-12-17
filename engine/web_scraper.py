"""Playwright Chromium web scraper and scheduled URL change-detection CLI."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
from typing import Any
from urllib.parse import urlparse

import requests


def _table_to_markdown(headers: list[str], rows: list[list[str]]) -> str:
    """Convert structured headers + rows into a GitHub-flavored Markdown table."""
    if not headers and not rows:
        return ""
    cols = headers or (rows[0] if rows else [])
    n_cols = len(cols)
    if n_cols == 0:
        return ""
    norm_head = [str(c).replace("|", "\\|").strip() for c in (headers or [""] * n_cols)]
    lines = [
        "| " + " | ".join(norm_head) + " |",
        "| " + " | ".join(["---"] * n_cols) + " |",
    ]
    body_rows = rows if headers else rows[1:]
    for row in body_rows:
        padded = [str(row[i] if i < len(row) else "").replace("|", "\\|").strip() for i in range(n_cols)]
        lines.append("| " + " | ".join(padded) + " |")
    return "\n".join(lines)


def scrape_webpage(
    url: str,
    capture_screenshot: bool = False,
    out_dir: str = "./scraped",
    timeout_ms: int = 25000,
) -> dict[str, Any]:
    """Scrape a webpage with headless Chromium, extract clean text/tables/Markdown, and optionally screenshot."""
    clean_url = (url or "").strip()
    parsed = urlparse(clean_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid URL for scraping: {clean_url!r}")

    os.makedirs(out_dir, exist_ok=True)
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
                viewport={"width": 1440, "height": 900},
                device_scale_factor=2,
            )
            page = context.new_page()
            try:
                page.goto(clean_url, wait_until="networkidle", timeout=min(12000, timeout_ms))
            except Exception:
                page.goto(clean_url, wait_until="domcontentloaded", timeout=timeout_ms)

            # Auto-scroll to trigger lazy-loaded content
            page.evaluate(
                """async () => {
                    const h = Math.min(document.body.scrollHeight || 2000, 4000);
                    for (let y = 0; y <= h; y += 450) {
                        window.scrollTo(0, y);
                        await new Promise(r => setTimeout(r, 80));
                    }
                    window.scrollTo(0, 0);
                }"""
            )
            page.wait_for_timeout(800)

            screenshot_path = ""
            screenshot_b64 = ""
            if capture_screenshot:
                screenshot_path = os.path.join(out_dir, "proof.png")
                page.screenshot(path=screenshot_path, full_page=True)
                with open(screenshot_path, "rb") as sf:
                    screenshot_b64 = base64.b64encode(sf.read()).decode("ascii")

            extracted = page.evaluate(
                """() => {
                    const title = (document.title || '').trim();
                    const metaDesc = (document.querySelector('meta[name="description"]')?.getAttribute('content') || '').trim();
                    const canonical = (document.querySelector('link[rel="canonical"]')?.getAttribute('href') || '').trim();

                    const clone = document.body.cloneNode(true);
                    clone.querySelectorAll('nav, footer, header, aside, script, style, noscript, iframe, [role="banner"], [role="navigation"], [class*="cookie" i], [id*="cookie" i], [class*="ad-" i]').forEach(el => el.remove());

                    const headings = [];
                    clone.querySelectorAll('h1, h2, h3, h4').forEach(h => {
                        const t = (h.innerText || '').replace(/\\s+/g, ' ').trim();
                        if (t) headings.push({ level: h.tagName.toLowerCase(), text: t });
                    });

                    const paragraphs = [];
                    clone.querySelectorAll('p, li').forEach(p => {
                        const t = (p.innerText || '').replace(/\\s+/g, ' ').trim();
                        if (t && t.length > 15) paragraphs.push(t);
                    });

                    const tables = [];
                    clone.querySelectorAll('table').forEach(tbl => {
                        const headers = [];
                        const rows = [];
                        tbl.querySelectorAll('tr').forEach((tr, rIdx) => {
                            const cells = Array.from(tr.querySelectorAll('th, td')).map(td => (td.innerText || '').replace(/\\s+/g, ' ').trim());
                            if (!cells.some(Boolean)) return;
                            if (rIdx === 0 && tr.querySelectorAll('th').length > 0) {
                                headers.push(...cells);
                            } else {
                                rows.push(cells);
                            }
                        });
                        if (headers.length || rows.length) tables.push({ headers, rows });
                    });

                    const rawText = (clone.innerText || '').replace(/\\n{3,}/g, '\\n\\n').trim();
                    return { title, metaDesc, canonical, headings, paragraphs, tables, rawText };
                }"""
            )
        finally:
            browser.close()

    title = str(extracted.get("title") or "")
    headings = extracted.get("headings") or []
    paragraphs = extracted.get("paragraphs") or []
    raw_tables = extracted.get("tables") or []
    tables_out: list[dict[str, Any]] = []
    md_parts: list[str] = []
    if title:
        md_parts.append(f"# {title}\n")
    for h in headings:
        lvl = int(str(h.get("level", "h2"))[1:]) if str(h.get("level", "")).startswith("h") else 2
        md_parts.append(f"{'#' * min(6, max(1, lvl))} {h.get('text', '')}")
    if paragraphs:
        md_parts.append("\n".join(paragraphs))
    for tb in raw_tables:
        hdrs = tb.get("headers") or []
        rws = tb.get("rows") or []
        md_tbl = _table_to_markdown(hdrs, rws)
        tables_out.append({"headers": hdrs, "rows": rws, "markdown": md_tbl})
        if md_tbl:
            md_parts.append(md_tbl)

    markdown_content = "\n\n".join(p for p in md_parts if p).strip()
    plain_text = re.sub(r"\s+", " ", str(extracted.get("rawText") or "")).strip()
    content_hash = hashlib.sha256(plain_text.encode("utf-8")).hexdigest()

    result: dict[str, Any] = {
        "url": clean_url,
        "domain": parsed.netloc,
        "title": title,
        "meta_description": str(extracted.get("metaDesc") or ""),
        "canonical_url": str(extracted.get("canonical") or clean_url),
        "headings": headings,
        "paragraphs": paragraphs,
        "tables": tables_out,
        "markdown_content": markdown_content,
        "plain_text": plain_text,
        "content_hash": content_hash,
        "screenshot_path": screenshot_path,
        "screenshot_base64": screenshot_b64,
    }
    with open(os.path.join(out_dir, "scraped.json"), "w", encoding="utf-8") as jf:
        json.dump(result, jf, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "scraped.md"), "w", encoding="utf-8") as mf:
        mf.write(markdown_content)
    return result


def post_ingest_callback(
    callback_url: str,
    secret: str,
    scraped: dict[str, Any],
    monitor_id: str = "",
    tenant_id: str = "",
    source_id: str = "",
    job_token: str = "",
) -> int:
    """POST scraped content payload to Next.js web-ingest webhook using scoped x-job-token."""
    payload = {
        "monitor_id": monitor_id,
        "tenant_id": tenant_id,
        "source_id": source_id,
        "url": scraped["url"],
        "title": scraped["title"],
        "markdown_content": scraped["markdown_content"],
        "plain_text": scraped["plain_text"],
        "tables": scraped["tables"],
        "content_hash": scraped["content_hash"],
        "screenshot_base64": scraped.get("screenshot_base64", ""),
    }
    headers = {"Content-Type": "application/json"}
    tok = (job_token or os.environ.get("JOB_TOKEN") or "").strip()
    if tok:
        print(f"::add-mask::{tok}", flush=True)
        headers["x-job-token"] = tok
    elif secret:
        headers["x-webhook-secret"] = secret.strip()
    resp = requests.post(callback_url, json=payload, headers=headers, timeout=30)
    print(f"[WebScraper] Callback {callback_url} -> HTTP {resp.status_code}", flush=True)
    resp.raise_for_status()
    return resp.status_code


def run_due_monitors(
    app_base_url: str,
    secret: str,
    monitor_id: str = "",
    out_dir: str = "./scraped",
) -> int:
    """Fetch due monitors from Next.js and scrape each URL, posting results back."""
    base = (app_base_url or "").strip().rstrip("/")
    if not base:
        print("[WatchURLs] APP_BASE_URL is not configured; exiting cleanly.")
        return 0
    headers = {"x-webhook-secret": secret.strip()} if secret else {}
    due_url = f"{base}/api/autopilot/due-monitors"
    if monitor_id:
        due_url += f"?monitor_id={monitor_id}"
    resp = requests.get(due_url, headers=headers, timeout=20)
    resp.raise_for_status()
    body = resp.json()
    monitors = body if isinstance(body, list) else (body.get("monitors") or [])
    if not monitors:
        print("[WatchURLs] 0 monitors due; exiting cleanly.")
        return 0

    ingest_url = f"{base}/api/webhooks/web-ingest"
    processed = 0
    for idx, mon in enumerate(monitors):
        m_url = str(mon.get("url") or "").strip()
        if not m_url:
            continue
        m_dir = os.path.join(out_dir, f"mon_{idx}")
        scraped = scrape_webpage(m_url, capture_screenshot=bool(mon.get("capture_screenshot", False)), out_dir=m_dir)
        post_ingest_callback(
            callback_url=ingest_url,
            secret=secret,
            scraped=scraped,
            monitor_id=str(mon.get("id") or mon.get("monitor_id") or ""),
            tenant_id=str(mon.get("tenant_id") or ""),
            source_id=str(mon.get("source_id") or ""),
        )
        processed += 1
    print(f"[WatchURLs] Processed {processed} due monitor(s).")
    return processed


def main() -> None:
    parser = argparse.ArgumentParser(description="Playwright Web Scraper & URL Watcher")
    parser.add_argument("--url", default="", help="Target webpage URL to scrape")
    parser.add_argument("--out-dir", default="./scraped", help="Output directory for scraped artifacts")
    parser.add_argument("--screenshot", action="store_true", help="Capture 1440x900 @2x PNG proof screenshot")
    parser.add_argument("--monitor-id", default="", help="Optional monitor ID")
    parser.add_argument("--tenant-id", default="", help="Optional tenant ID")
    parser.add_argument("--source-id", default="", help="Optional source ID")
    parser.add_argument("--callback-url", default="", help="Webhook URL to POST scraped JSON")
    parser.add_argument("--callback-secret", default="", help="Legacy webhook secret header value (transition fallback)")
    parser.add_argument("--job-token", default="", help="Scoped job token for x-job-token header")
    parser.add_argument("--watch-due", action="store_true", help="Poll APP_BASE_URL for due monitors and scrape")
    args = parser.parse_args()

    job_token = (args.job_token or os.environ.get("JOB_TOKEN") or "").strip()
    if job_token:
        print(f"::add-mask::{job_token}", flush=True)
    secret = (args.callback_secret or os.environ.get("WEB_INGEST_SECRET") or "").strip()
    if args.watch_due:
        app_base = os.environ.get("APP_BASE_URL", "").strip()
        run_due_monitors(app_base, secret, monitor_id=args.monitor_id.strip(), out_dir=args.out_dir)
        return

    if not args.url.strip():
        raise SystemExit("--url is required unless --watch-due is set")

    scraped = scrape_webpage(args.url.strip(), capture_screenshot=args.screenshot, out_dir=args.out_dir)
    print(f"[WebScraper] Scraped {scraped['url']} (hash={scraped['content_hash'][:12]}, tables={len(scraped['tables'])})")
    if args.callback_url.strip():
        post_ingest_callback(
            callback_url=args.callback_url.strip(),
            secret=secret,
            scraped=scraped,
            monitor_id=args.monitor_id.strip(),
            tenant_id=args.tenant_id.strip(),
            source_id=args.source_id.strip(),
            job_token=job_token,
        )


if __name__ == "__main__":
    main()
