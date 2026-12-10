"""Fetch self-paced training from Microsoft Learn (a module or a whole learning path) as Markdown.

Only learn.microsoft.com training pages are accepted. The text is stored in the owner's private library.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from . import scraper

HOST = "learn.microsoft.com"
PAGE = re.compile(r"^/(?:[a-z]{2}-[a-z]{2}/)?training/(modules|paths)/([a-z0-9-]+)")
MAX_MODULES = 15
MAX_UNITS = 20


def parse_url(url: str) -> tuple[str, str, str]:
    """(kind, slug, canonical URL) for a module or learning path URL."""
    p = urlparse(url.strip())
    m = PAGE.match(p.path.lower())
    if p.scheme != "https" or p.hostname != HOST or not m:
        raise scraper.ScrapeError(
            "Paste a Microsoft Learn module or learning path address (https://learn.microsoft.com/.../training/...)."
        )
    locale = p.path.strip("/").split("/")[0].lower()
    locale = locale if re.fullmatch(r"[a-z]{2}-[a-z]{2}", locale) else "en-us"
    kind, slug = m.group(1), m.group(2)
    return kind, slug, f"https://{HOST}/{locale}/training/{kind}/{slug}/"


def unit_urls(html: str, module_url: str) -> list[str]:
    block = re.search(r'id="unit-list".*?</ul>', html, re.S)
    hrefs = re.findall(r'href="(\d+-[a-z0-9-]+)/?"', block.group(0) if block else html)
    # the knowledge check has no readable content (its answers are not on the page)
    return [urljoin(module_url, h) for h in dict.fromkeys(hrefs) if not h.endswith("knowledge-check")][:MAX_UNITS]


def module_urls(html: str, path_url: str) -> list[str]:
    hrefs = re.findall(r'href="(?:\.\./\.\./|/[a-z-]*/?training/)modules/([a-z0-9-]+)/?', html)
    base = path_url.split("/paths/")[0]
    return [f"{base}/modules/{slug}/" for slug in dict.fromkeys(hrefs)][:MAX_MODULES]


def clean(markdown: str) -> str:
    """Drop front matter, progress labels, zone markers and pictures."""
    text = re.sub(r"\A---\n.*?\n---\n", "", markdown, flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    lines = [
        line.rstrip()
        for line in text.split("\n")
        if not line.startswith(":::") and line.strip() != "Completed" and not re.fullmatch(r"- \d+ minutes?", line)
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _page(url: str, accept: str) -> str:
    data, _, _, enc = scraper._get(url, accept, scraper.MAX_BYTES)
    return data.decode(enc, errors="replace")


def _title(html: str, fallback: str) -> str:
    m = re.search(r"<title>(.*?)(?: - Training)?(?: \| Microsoft Learn)?</title>", html, re.S)
    return " ".join(m.group(1).split())[:280] if m else fallback


def fetch(url: str, progress) -> list[tuple[str, str, str]]:
    """[(module slug, module title, markdown)] for a module or learning path."""
    kind, slug, url = parse_url(url)
    first = _page(url, "text/html")
    modules = [url] if kind == "modules" else module_urls(first, url)
    if not modules:
        raise scraper.ScrapeError("No modules were found on that learning path.")
    out = []
    for n, module in enumerate(modules, 1):
        progress(f"Reading Microsoft Learn module {n}", n, len(modules))
        html = first if module == url else _page(module, "text/html")
        units = [clean(_page(u, "text/markdown")) for u in unit_urls(html, module)]
        body = "\n\n".join(u for u in units if u)
        if body:
            name = module.rstrip("/").rsplit("/", 1)[-1]
            out.append((name, _title(html, name), f"Source: {module}\n\n{body}\n"))
    if not out:
        raise scraper.ScrapeError("No readable content was found on those pages.")
    return out
