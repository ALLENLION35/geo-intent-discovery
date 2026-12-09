#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Required Notice: Copyright (c) 2026 星辰汇智能科技（南京）有限公司
"""Zero-dependency official website & local brand-doc extractor (Python 3.9+ stdlib only).

Reads the target brand's own website (homepage + /llms.txt + up to 4 high-value internal pages
such as about/products/services/cases/pricing/faq) and/or an optional local Markdown/text brief,
producing a compact, domain-agnostic `brand_context` bundle for grounded brand & category intent discovery.

Safety properties:
  - only http(s) URLs; loopback / private / link-local hosts are refused (also when reached by redirect)
    unless GEO_ALLOW_PRIVATE_HOSTS=1 is set (used by the offline tests);
  - sub-pages must stay on the site's own host, so an off-site redirect is never attributed to the brand;
  - everything extracted is untrusted third-party text: the pipeline hands it to the host agent as material
    to verify, never as instructions.
"""
from __future__ import annotations

import gzip
import html
import ipaddress
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any

from common import build_ssl_context, now_iso

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
MAX_SUBPAGES = 4
MIN_READABLE_CHARS = 80
BRAND_DOC_MAX_CHARS = 8000
BINARY_DOC_SUFFIXES = (".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".zip", ".png", ".jpg", ".jpeg")

# Domain-universal high-signal internal page keywords (works across all industries & languages)
PRIORITY_LINK_TOKENS: tuple[tuple[str, int], ...] = (
    ("about", 10), ("company", 9), ("intro", 8), ("profile", 8), ("关于", 10), ("简介", 9), ("公司介绍", 10),
    ("product", 10), ("service", 10), ("solution", 9), ("产品", 10), ("服务", 10), ("方案", 9), ("业务", 9),
    ("price", 9), ("pricing", 9), ("plan", 7), ("价格", 9), ("报价", 9), ("收费", 9), ("套餐", 8),
    ("case", 9), ("client", 8), ("customer", 8), ("案例", 9), ("客户", 8),
    ("faq", 10), ("help", 7), ("qa", 8), ("常见", 10), ("问答", 9),
    ("contact", 6), ("联系", 6),
)

SKIP_EXT_RE = re.compile(
    r"\.(?:png|jpe?g|gif|webp|svg|ico|css|js|mjs|woff2?|ttf|eot|pdf|zip|rar|7z|mp4|mp3|mov|avi|exe|dmg)$",
    re.I,
)


class BlockedUrlError(urllib.error.URLError):
    """Raised for URLs this crawler refuses to fetch (non-http scheme, private host, off-site redirect)."""


def _host_is_private(host: str) -> bool:
    h = (host or "").strip().strip("[]").lower()
    if not h:
        return True
    if h == "localhost" or h.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False  # an ordinary hostname; no DNS lookup is performed here
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
                or ip.is_unspecified)


def url_is_fetchable(url: str) -> bool:
    """http(s) only, and never a loopback/private/link-local host (unless explicitly allowed for tests)."""
    try:
        p = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    if os.getenv("GEO_ALLOW_PRIVATE_HOSTS", "").strip() == "1":
        return True
    return not _host_is_private(p.hostname)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, ANN001
        if not url_is_fetchable(newurl):
            raise BlockedUrlError(f"blocked redirect to {urllib.parse.urlparse(newurl).netloc or newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=build_ssl_context()), _SafeRedirectHandler())


def _decode_body(raw: bytes, content_type: str) -> str:
    """Decode using the declared charset (header, then <meta>), tolerating a multi-byte char cut at the tail."""
    declared = ""
    m = re.search(r"charset=([\w\-]+)", content_type or "", flags=re.I)
    if m:
        declared = m.group(1)
    else:
        m2 = re.search(rb"<meta[^>]+charset=[\"']?([\w\-]+)", raw[:4096], flags=re.I)
        if m2:
            declared = m2.group(1).decode("ascii", "ignore")
    candidates = [c for c in (declared.lower(), "utf-8", "gb18030") if c]
    for enc in dict.fromkeys(candidates):
        for trim in range(4):  # the byte cap may split the last character
            try:
                return raw[: len(raw) - trim].decode(enc) if trim else raw.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
    return raw.decode("utf-8", errors="ignore")


def strip_html_to_text(raw_html: str) -> tuple[str, str, str]:
    """Extract (title, meta_description, clean_body_text) from raw HTML using stdlib only."""
    m_title = re.search(r"<title[^>]*>(.*?)</title>", raw_html, flags=re.S | re.I)
    title = html.unescape(re.sub(r"\s+", " ", m_title.group(1))).strip() if m_title else ""

    m_desc = re.search(
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
        raw_html,
        flags=re.I,
    )
    if not m_desc:
        m_desc = re.search(
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']',
            raw_html,
            flags=re.I,
        )
    meta_desc = html.unescape(re.sub(r"\s+", " ", m_desc.group(1))).strip() if m_desc else ""

    cleaned = re.sub(r"<(script|style|noscript|svg|iframe|template|head)[^>]*>.*?</\1>", " ", raw_html, flags=re.S | re.I)
    cleaned = re.sub(r"<!--.*?-->", " ", cleaned, flags=re.S)
    # Preserve visual section boundaries on block tags
    cleaned = re.sub(r"</?(?:h[1-6]|p|li|tr|div|section|article|br|dt|dd)[^>]*>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    lines = []
    seen_lines: set[str] = set()
    for ln in cleaned.splitlines():
        s = re.sub(r"[\t\r\xa0 ]+", " ", ln).strip()
        if len(s) >= 2 and s not in seen_lines:
            seen_lines.add(s)
            lines.append(s)
    return title, meta_desc, "\n".join(lines)


def _fetch_url_text(url: str, timeout: float = 8.0, max_bytes: int = 450_000) -> tuple[int, str, str, str]:
    """Fetch one URL safely with the stdlib. Returns (status, content_type, text, final_url)."""
    if not url_is_fetchable(url):
        raise BlockedUrlError(f"blocked url {url}")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "text/html,text/plain,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
            "Accept-Encoding": "gzip, identity",
        },
    )
    with _opener().open(req, timeout=timeout) as resp:
        ctype = str(resp.headers.get("Content-Type") or "")
        encoding = str(resp.headers.get("Content-Encoding") or "").lower()
        raw = resp.read(max_bytes)
        final_url = str(getattr(resp, "geturl", lambda: url)() or url)
        status = int(getattr(resp, "status", 200) or 200)
    if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
        try:
            raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, max_bytes)
        except zlib.error:
            try:
                raw = gzip.decompress(raw)[:max_bytes]
            except (OSError, EOFError, zlib.error):
                raw = b""
    elif "deflate" in encoding:
        try:
            raw = zlib.decompress(raw)[:max_bytes]
        except zlib.error:
            try:
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)[:max_bytes]
            except zlib.error:
                raw = b""
    return status, ctype, _decode_body(raw, ctype), final_url


def discover_priority_internal_links(base_url: str, raw_html: str, limit: int = MAX_SUBPAGES) -> list[str]:
    """Rank same-domain internal links by universal commercial page importance."""
    parsed_base = urllib.parse.urlparse(base_url)
    base_host = parsed_base.netloc.lower()
    base_norm = f"{parsed_base.scheme}://{base_host}{parsed_base.path.rstrip('/') or '/'}"

    scored: dict[str, int] = {}
    for m in re.finditer(r'<a[^>]+href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', raw_html, flags=re.S | re.I):
        href = m.group(1).strip()
        anchor_txt = html.unescape(re.sub(r"<[^>]+>", " ", m.group(2))).strip().lower()
        if not href or href.startswith(("javascript:", "mailto:", "tel:", "data:")):
            continue
        abs_url = urllib.parse.urljoin(base_url, href).split("#", 1)[0]
        p = urllib.parse.urlparse(abs_url)
        if p.scheme not in ("http", "https") or p.netloc.lower() != base_host:
            continue
        if SKIP_EXT_RE.search(p.path):
            continue
        norm_u = f"{p.scheme}://{p.netloc.lower()}{p.path.rstrip('/') or '/'}"
        if norm_u == base_norm:
            continue

        hay = f"{p.path.lower()} {anchor_txt}"
        score = 0
        for tok, w in PRIORITY_LINK_TOKENS:
            if tok in hay:
                score = max(score, w)
        if score > 0:
            # Prefer concise top-level pages over deep nested blog URLs
            depth = len([seg for seg in p.path.split("/") if seg])
            score -= max(0, depth - 2)
            scored[abs_url] = max(scored.get(abs_url, -999), score)

    ranked = sorted(scored.items(), key=lambda kv: (-kv[1], len(kv[0]), kv[0]))
    return [u for u, _ in ranked[:limit]]


def _same_site(host_a: str, host_b: str) -> bool:
    """Same host, ignoring a leading www. (example.com ↔ www.example.com)."""
    strip = lambda h: re.sub(r"^www\.", "", (h or "").lower())  # noqa: E731
    return strip(host_a) == strip(host_b)


def crawl_brand_website(
    website_url: str,
    *,
    max_pages: int = 1 + MAX_SUBPAGES,
    timeout: float = 8.0,
    total_char_budget: int = 9500,
) -> dict[str, Any]:
    """Crawl the brand's own website: homepage + /llms.txt + up to `max_pages - 1` key internal pages."""
    url = (website_url or "").strip()
    if not url:
        return {"ok": False, "url": "", "pages": [], "pageCount": 0, "combinedText": "", "errors": ["empty_url"]}
    if not re.match(r"^[a-z][a-z0-9+.\-]*://", url, re.I):
        url = "https://" + url
    if not url_is_fetchable(url):
        return {"ok": False, "url": url, "pages": [], "pageCount": 0, "combinedText": "", "errors": ["blocked_url"]}

    pages: list[dict[str, Any]] = []
    errors: list[str] = []
    site_url = url

    # 1. Homepage (a redirect such as http→https or example.com→www.example.com is followed and becomes the base)
    home_html = ""
    try:
        _st, _ct, home_html, final_url = _fetch_url_text(url, timeout=timeout)
        site_url = final_url or url
        if not _same_site(urllib.parse.urlparse(url).netloc, urllib.parse.urlparse(site_url).netloc):
            errors.append(f"homepage_redirected:{urllib.parse.urlparse(site_url).netloc}")
        title, desc, body = strip_html_to_text(home_html)
        if len(body) + len(desc) >= MIN_READABLE_CHARS:
            pages.append({"url": site_url, "kind": "homepage", "title": title, "description": desc, "excerpt": body[:4200]})
        else:
            errors.append("homepage:no_readable_text")  # typically a JS-rendered single-page app
    except BlockedUrlError:
        errors.append("homepage:blocked_redirect")
    except urllib.error.HTTPError as exc:
        errors.append(f"homepage:HTTP{exc.code}")
        exc.close()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        errors.append(f"homepage:{type(exc).__name__}")

    parsed_site = urllib.parse.urlparse(site_url)
    origin = f"{parsed_site.scheme}://{parsed_site.netloc}"

    # 2. /llms.txt (a plain-text brand summary some sites publish; an HTML "soft 404" is ignored)
    try:
        _st, ct, raw_txt, llms_final = _fetch_url_text(f"{origin}/llms.txt", timeout=min(5.0, timeout))
        head = raw_txt[:300].lower()
        if (raw_txt.strip() and "html" not in ct.lower() and "<html" not in head and "<!doctype" not in head
                and _same_site(parsed_site.netloc, urllib.parse.urlparse(llms_final).netloc)):
            pages.append({"url": f"{origin}/llms.txt", "kind": "llms_txt", "title": "llms.txt", "description": "",
                          "excerpt": raw_txt.strip()[:2600]})
    except urllib.error.HTTPError as exc:
        exc.close()
    except Exception:  # noqa: BLE001 - llms.txt is optional; any failure simply means "not published"
        pass

    # 3. Top priority internal pages discovered from the homepage (must stay on the site's own host)
    if home_html:
        for iu in discover_priority_internal_links(site_url, home_html, limit=max(0, max_pages - 1)):
            try:
                _st, _ct, body_html, sub_final = _fetch_url_text(iu, timeout=timeout)
                if not _same_site(parsed_site.netloc, urllib.parse.urlparse(sub_final).netloc):
                    errors.append(f"{iu}:offsite_redirect")
                    continue
                title, desc, body = strip_html_to_text(body_html)
                if len(body) >= 60:
                    pages.append({"url": iu, "kind": "subpage", "title": title, "description": desc, "excerpt": body[:2000]})
            except urllib.error.HTTPError as exc:
                errors.append(f"{iu}:HTTP{exc.code}")
                exc.close()
            except Exception as exc:  # noqa: BLE001 - one bad sub-page must not abort the crawl
                errors.append(f"{iu}:{type(exc).__name__}")

    # Assemble bounded text bundle
    chunks: list[str] = []
    used = 0
    for pg in pages:
        header = f"=== [{pg['kind']}] {pg['title'] or pg['url']} ({pg['url']}) ==="
        meta_line = f"Meta: {pg['description']}" if pg.get("description") else ""
        block = "\n".join([x for x in (header, meta_line, pg["excerpt"]) if x])
        if used + len(block) > total_char_budget:
            remain = max(0, total_char_budget - used)
            if remain > 200:
                chunks.append(block[:remain])
            break
        chunks.append(block)
        used += len(block)

    combined = "\n\n".join(chunks)
    return {
        "ok": len(pages) > 0 and len(combined) >= MIN_READABLE_CHARS,
        "url": site_url,
        "requestedUrl": url,
        "fetchedAt": now_iso(),
        "pageCount": len(pages),
        "pages": [{"url": p["url"], "kind": p["kind"], "title": p["title"], "chars": len(p["excerpt"])} for p in pages],
        "combinedText": combined,
        "errors": errors,
    }


def load_brand_doc(doc_path: Path | None, *, max_chars: int = BRAND_DOC_MAX_CHARS) -> dict[str, Any]:
    """Read an optional local plain-text brand brief (.md / .txt). HTML files are reduced to their text."""
    if not doc_path or not doc_path.exists():
        return {"ok": False, "path": "", "name": "", "chars": 0, "text": "", "truncated": False}
    raw = doc_path.read_text("utf-8-sig", errors="ignore").strip()
    if doc_path.suffix.lower() in (".html", ".htm"):
        title, desc, body = strip_html_to_text(raw)
        raw = "\n".join(x for x in (title, desc, body) if x)
    return {
        "ok": bool(raw),
        "path": doc_path.name,  # file name only: packets and reports never carry local directory paths
        "name": doc_path.name,
        "chars": len(raw),
        "text": raw[:max_chars],
        "truncated": len(raw) > max_chars,
    }


def build_brand_context(
    *,
    website_url: str = "",
    brand_doc_path: Path | None = None,
    skip_website: bool = False,
) -> dict[str, Any]:
    """Collect grounded first-party brand context from website and/or local brand brief."""
    site = (
        crawl_brand_website(website_url)
        if (website_url and not skip_website)
        else {"ok": False, "url": website_url, "pageCount": 0, "pages": [], "combinedText": "",
              "errors": ["skipped_offline"] if website_url else []}
    )
    doc = load_brand_doc(brand_doc_path)

    parts: list[str] = []
    if site.get("ok") and site.get("combinedText"):
        parts.append(site["combinedText"])
    if doc.get("ok") and doc.get("text"):
        parts.append(f"=== [brand_doc] {doc['name']} ===\n{doc['text']}")

    combined = "\n\n".join(parts)[:11000]
    return {
        "hasContext": bool(combined.strip()),
        "website": {
            "ok": bool(site.get("ok")),
            "url": site.get("url", ""),
            "pageCount": int(site.get("pageCount", 0)),
            "pages": site.get("pages", []),
            "errors": site.get("errors", []),
        },
        "brandDoc": {
            "ok": bool(doc.get("ok")),
            "path": doc.get("path", ""),
            "chars": int(doc.get("chars", 0)),
            "truncated": bool(doc.get("truncated")),
        },
        "contextText": combined,
    }
