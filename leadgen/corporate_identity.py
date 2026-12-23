"""Bounded read-only corporate identity pilot: exact legal INN/name on an exact page.

Only explicit HTTPS www/non-www canonicalization is allowed, at most once.
The new host is independently resolved, TLS-validated, and robots-checked.
No contact fields, raw page bodies, PDF contents, or account lookups are returned.
"""
from __future__ import annotations

import re
import time
from datetime import date
from urllib.parse import urljoin, urlsplit

from . import public_company_pdf as _guard

CANONICAL_REDIRECTS = {301, 302, 307, 308}
MAX_REQUESTS = 6
MAX_PAGES = 3
PAGE_LIMIT = 512 * 1024
ROBOTS_LIMIT = 65536
PAGE_MIMES = {"text/html", "application/xhtml+xml"}
LINK_RE = re.compile(r"(?:pravov|rekviz|requis|legal|sveden|contact|kontakt|about|company|kompani)", re.I)
FIRST_RE = re.compile(r"pravov|rekviz|requis|legal|sveden", re.I)
NO_LINK_RE = re.compile(r"(?:^|/)(?:login|logout|auth|account|admin|api|search|cart|checkout|register)(?:/|$)", re.I)
# Known multi-entity directories cannot establish an operator-owned website.
AGGREGATOR_HOSTS = frozenset({
    "rusprofile.ru", "checko.ru", "list-org.com", "spark-interfax.ru",
    "focus.kontur.ru", "kontur.ru", "companium.ru", "ruinn.ru", "star-pro.ru",
    "heveya.ru", "e-disclosure.azipi.ru", "saby.ru", "synapsenet.ru", "2gis.ru",
    "yandex.ru", "vk.com", "hh.ru", "avito.ru", "t.me", "ok.ru",
})
def _aggregator(host):
    return any(host == x or host.endswith("." + x) for x in AGGREGATOR_HOSTS)

NON_PAGE_RE = re.compile(r"\.(?:pdf|zip|rar|7z|docx?|xlsx?|pptx?|jpg|jpeg|png|gif|webp|svg|mp4|mp3|exe)(?:$)", re.I)


def _canonical_target(source_url: str, location: str | None) -> str | None:
    """Return a single explicit same-path canonical host change, or None.

    No guessed alternates, relative redirects, URL credentials, protocol changes,
    port overrides, encodings, query strings, fragments or cross-domain redirects.
    """
    if not isinstance(location, str) or not location.startswith("https://") or len(location) > 600:
        return None
    try:
        old, new = urlsplit(source_url), urlsplit(location)
        src, dst = old.hostname, new.hostname
        if not src or not dst or old.query or new.query or old.fragment or new.fragment:
            return None
        if src.startswith("www.www.") or dst.startswith("www.www."):
            return None
        if dst != (src[4:] if src.startswith("www.") else "www." + src):
            return None
        if not dst or not _guard.HOST.fullmatch(dst) or len(dst) > 253:
            return None
        if (new.path or "/") != (old.path or "/"):
            return None
        value = location if new.path else location + "/"
        _guard._url(value, dst)
        return value
    except (ValueError, TypeError):
        return None


def _links(parser, url, host, seen):
    result = set()
    for href in parser.links:
        try:
            if (not isinstance(href, str) or not href.isascii()
                    or any(ch in href for ch in ("\\", "%", "#", "?"))):
                continue
            if any(part in (".", "..") for part in urlsplit(href).path.split("/")):
                continue
            target = urljoin(url, href)
            p = _guard._url(target, host)
            if (p.query or p.fragment or target in seen or NON_PAGE_RE.search(p.path)
                    or NO_LINK_RE.search(p.path) or not LINK_RE.search(p.path)):
                continue
            result.add(target)
        except (ValueError, TypeError):
            continue
    return sorted(result, key=lambda u: (not bool(FIRST_RE.search(urlsplit(u).path)), len(u), u))[:2]


def _identity(html: str, review: dict):
    """Match only the visible page, never a site or brand as a whole."""
    parser = _guard._Anchors()
    parser.feed(html)
    visible = " ".join(parser.text)
    ids = _guard.INN_LABEL.findall(" ".join(visible.split()))
    if any(i != review["inn"] for i in ids):
        return "identity_conflict", parser, 0
    name = _guard._identity_norm(review["legal_name"])
    exact_name = bool(re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", _guard._identity_norm(visible)))
    if review["inn"] not in ids or not exact_name:
        return "identity_unverified", parser, 0
    analysis = _guard._discover_analysis(html, review)
    if analysis["status"] not in ("review_required", "no_eligible_links"):
        return "identity_unverified", parser, 0
    return "identity_verified", parser, len(analysis["urls"])


def discover_company_identity(inn: str, legal_name: str, host: str, *, fetch=None, initial_url=None) -> dict:
    """Bounded pilot entry point. Production card reads must not call this."""
    fetch = fetch or _guard._https
    checked_on = date.today().isoformat()
    result = {"status": "not_checked", "requests": 0, "checked_on": checked_on,
              "checked_pages": [], "redirects": [], "verified_url": None,
              "verified_host": None, "pdf_candidate_count": 0, "scope": "exact_page_only"}
    try:
        base = "https://" + host + "/"
        if initial_url is not None:
            start = _guard._url(initial_url, host)
            if start.query or start.fragment or NON_PAGE_RE.search(start.path) or NO_LINK_RE.search(start.path):
                raise ValueError("disallowed candidate page")
            base = initial_url
        identity = {"inn": inn, "legal_name": legal_name, "host": host,
                    "page_url": base, "reviewed_on": checked_on}
        _guard.discover_review(identity)
    except (TypeError, ValueError):
        result["status"] = "invalid_candidate"
        return result

    if _aggregator(host):
        result["status"] = "aggregator_excluded"
        return result

    deadline = time.monotonic() + 22
    active_host = host
    robots_cache = {}
    seen = set()
    pending = [base]
    page_count = 0

    def request(url, mimes, size):
        if result["requests"] >= MAX_REQUESTS or time.monotonic() >= deadline:
            raise _guard.FetchError("budget_exhausted")
        h = urlsplit(url).hostname
        _guard._url(url, h)
        result["requests"] += 1
        return fetch(url, h, deadline, mimes=mimes, max_body=size, expose_http=True)

    def issue(ex, is_robots):
        code = getattr(ex, "http_status", None)
        if code == 429:
            return "rate_limited"
        if code in (401, 403, 451):
            return "access_denied"
        if isinstance(code, int) and 300 <= code < 400:
            return "redirect_disallowed"
        if ex.status in ("blocked", "budget_exhausted"):
            return ex.status
        return "robots_unavailable" if is_robots else "unavailable"

    def switch(url, ex):
        nonlocal active_host
        if result["redirects"] or getattr(ex, "http_status", None) not in CANONICAL_REDIRECTS:
            return None
        target = _canonical_target(url, getattr(ex, "location", None))
        if not target:
            return None
        target_host = urlsplit(target).hostname
        if _aggregator(target_host):
            return None
        _guard.discover_review({**identity, "host": target_host,
                                "page_url": "https://" + target_host + "/"})
        result["redirects"].append({"from": url, "to": target})
        active_host = target_host
        pending.clear()
        return target

    def ensure_robots(h):
        robots_url = "https://" + h + "/robots.txt"
        if h in robots_cache:
            return h
        try:
            robots_cache[h] = request(robots_url, {"text/plain"}, ROBOTS_LIMIT)
            return h
        except _guard.FetchError as ex:
            target = switch(robots_url, ex)
            if target:
                target_host = urlsplit(target).hostname
                try:
                    robots_cache[target_host] = request(target, {"text/plain"}, ROBOTS_LIMIT)
                    return target_host
                except _guard.FetchError as ex2:
                    result["status"] = issue(ex2, True)
            else:
                result["status"] = issue(ex, True)
            return None

    try:
        h = ensure_robots(active_host)
        if not h:
            return result
        # The robots redirect, if any, was an explicit same-path canonical redirect.
        if h != host:
            pending[:] = ["https://" + h + urlsplit(base).path]
        while pending and page_count < MAX_PAGES and result["requests"] < MAX_REQUESTS:
            url = pending.pop(0)
            if url in seen:
                continue
            seen.add(url)
            h = urlsplit(url).hostname
            if h != active_host or h not in robots_cache:
                result["status"] = "redirect_disallowed"
                return result
            if not _guard._robots_allowed(robots_cache[h], urlsplit(url).path):
                result["checked_pages"].append({"url": url, "status": "robots_disallowed"})
                result["status"] = "robots_disallowed"
                continue
            page_count += 1
            try:
                raw = request(url, PAGE_MIMES, PAGE_LIMIT)
            except _guard.FetchError as ex:
                target = switch(url, ex)
                if target:
                    # Re-evaluate the exact final robots before accessing redirected page.
                    target_host = urlsplit(target).hostname
                    if ensure_robots(target_host) != target_host:
                        return result
                    if not _guard._robots_allowed(robots_cache[target_host], urlsplit(target).path):
                        result["status"] = "robots_disallowed"
                        return result
                    try:
                        raw = request(target, PAGE_MIMES, PAGE_LIMIT)
                        url, h = target, target_host
                        seen.add(url)
                    except _guard.FetchError as ex2:
                        result["status"] = issue(ex2, False)
                        return result
                else:
                    status = issue(ex, False)
                    result["checked_pages"].append({"url": url, "status": status})
                    result["status"] = status
                    if status in ("access_denied", "rate_limited", "redirect_disallowed", "blocked", "budget_exhausted"):
                        return result
                    continue
            try:
                html = raw.decode("utf-8-sig")
                review = {**identity, "host": h, "page_url": url}
                status, parser, pdf_count = _identity(html, review)
                result["checked_pages"].append({"url": url, "status": status})
                result["status"] = status
                if status == "identity_conflict":
                    return result
                if status == "identity_verified":
                    result.update(verified_url=url, verified_host=h, pdf_candidate_count=pdf_count)
                    return result
                if initial_url is None and urlsplit(url).path == "/":
                    pending.extend(_links(parser, url, h, seen))
            except (UnicodeError, ValueError):
                result["status"] = "unavailable"
                result["checked_pages"].append({"url": url, "status": "unavailable"})
        return result
    except (ValueError, TypeError):
        result["status"] = "invalid_candidate"
        return result
