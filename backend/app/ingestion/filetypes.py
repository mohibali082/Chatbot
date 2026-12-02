"""Decide what kind of file was uploaded, from its extension *and* its first bytes."""

from __future__ import annotations

from pathlib import PurePath

from app.core.errors import IngestionError

PDF_EXTENSIONS = {".pdf"}
TEXT_EXTENSIONS = {".txt", ".md", ".markdown"}
VIDEO_EXTENSIONS = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}

SUPPORTED_DESCRIPTION = "PDF (.pdf), text (.txt, .md) or video (.mp4, .mov, .webm)"


def safe_filename(name: str | None) -> str:
    base = PurePath((name or "upload").replace("\\", "/")).name.strip() or "upload"
    cleaned = "".join(ch for ch in base if ch.isprintable() and ch not in '<>:"|?*')
    return cleaned[:200] or "upload"


def detect_kind(filename: str, head: bytes) -> tuple[str, str]:
    """Return (kind, mime_type) or raise IngestionError for unsupported or mislabelled files."""
    ext = PurePath(filename).suffix.lower()
    if ext in PDF_EXTENSIONS:
        if not head.startswith(b"%PDF-"):
            raise IngestionError("The file has a .pdf extension but is not a valid PDF.")
        return "pdf", "application/pdf"
    if ext in TEXT_EXTENSIONS:
        if b"\x00" in head:
            raise IngestionError("The file looks binary, not like plain text.")
        return "text", "text/markdown" if ext in {".md", ".markdown"} else "text/plain"
    if ext in VIDEO_EXTENSIONS:
        is_iso_media = len(head) >= 12 and head[4:8] == b"ftyp"
        is_webm = head.startswith(b"\x1a\x45\xdf\xa3")
        if (ext == ".webm" and not is_webm) or (ext != ".webm" and not is_iso_media):
            raise IngestionError("The file extension says video, but the content is not a supported video.")
        return "video", VIDEO_EXTENSIONS[ext]
    raise IngestionError(f"Unsupported file type '{ext or 'none'}'. Upload {SUPPORTED_DESCRIPTION}.")


def decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")
