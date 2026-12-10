"""Study material and own notes: stored in the database (so backups include them), shown in the browser.

Only types that are safe to serve are accepted; HTML and SVG are refused because they could run scripts.
"""

from __future__ import annotations

import re
from html import escape
from urllib.parse import quote

from . import extract, images

MAX_BYTES = 50 * 1024 * 1024
MAX_FILES = 20
TEXT_PREVIEW_CHARS = 500_000
TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class LibraryError(Exception):
    pass


def check(filename: str, data: bytes) -> str:
    """Return the MIME type for an acceptable file; the content must match the extension."""
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    mime = TYPES.get(ext)
    if not mime:
        raise LibraryError("Use PDF, Word (.docx), Markdown, text or a PNG, JPEG, GIF or WebP picture.")
    if not data:
        raise LibraryError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise LibraryError("The file is larger than 50 MB.")
    if mime == "application/pdf" and not data.startswith(b"%PDF-"):
        raise LibraryError("This is not a real PDF file.")
    if mime.startswith("image/") and images.sniff(data) != mime:
        raise LibraryError("The picture content does not match its file extension.")
    if ext == ".docx" and not data.startswith(b"PK"):
        raise LibraryError("This is not a real .docx file.")
    return mime


def opens_directly(mime: str) -> bool:
    """PDF and pictures are shown by the browser itself; other types get a text view."""
    return mime == "application/pdf" or mime.startswith("image/")


def text_preview(filename: str, data: bytes) -> str:
    try:
        text = (
            extract.extract_text(filename, data)
            if filename.lower().endswith(".docx")
            else data.decode("utf-8", errors="replace")
        )
    except extract.ExtractError as exc:
        return f"No preview available: {exc}"
    return text[:TEXT_PREVIEW_CHARS]


def markdown_html(text: str) -> str:
    """A very small, safe Markdown view: everything is escaped first; only headings, lists and bold are added."""

    def inline(s: str) -> str:
        return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escape(s))

    out: list[str] = []
    in_list = False
    for line in text.split("\n"):
        item = re.match(r"\s*(?:[-*]|\d+\.)\s+(.*)", line)
        if item:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline(item.group(1))}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        head = re.match(r"(#{1,4})\s+(.*)", line)
        if head:
            level = min(len(head.group(1)) + 1, 4)
            out.append(f"<h{level}>{inline(head.group(2))}</h{level}>")
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def disposition(filename: str, download: bool) -> str:
    kind = "attachment" if download else "inline"
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in filename) or "file"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def human_size(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MB" if n >= 1024 * 1024 else f"{max(1, round(n / 1024))} KB"
