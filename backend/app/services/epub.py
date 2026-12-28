import io
import logging
import posixpath
import re
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path

from app.core.languages import detect_language_from_text

logger = logging.getLogger(__name__)

MAX_XML_BYTES = 2 * 1024 * 1024  # 2 MiB guard for container/OPF XML
MAX_COVER_BYTES = 10 * 1024 * 1024  # 10 MiB guard for cover image
MAX_TEXT_LENGTH = 500

MIME_TO_EXTENSION: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


class InvalidEpubError(Exception):
    """Raised when an uploaded file is not a valid EPUB or exceeds limits."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class EpubMetadata:
    title: str
    author: str | None
    cover_bytes: bytes | None
    cover_extension: str | None
    metadata_language: str | None = None
    detected_language: str = "en-IN"
    language_detection_source: str = "default"


def sanitize_original_filename(filename: str | None) -> str:
    """Strip directory components and validate an EPUB filename."""
    if not filename:
        raise InvalidEpubError("Missing filename for uploaded EPUB.")

    cleaned = Path(filename.replace("\\", "/")).name.strip()
    if not cleaned or not cleaned.lower().endswith(".epub"):
        raise InvalidEpubError("Only .epub files are supported.")

    if len(cleaned) > 255:
        stem = cleaned[:-5][:250]
        cleaned = f"{stem}.epub"

    return cleaned


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _read_zip_member_limited(
    archive: zipfile.ZipFile,
    member_name: str,
    max_bytes: int,
) -> bytes:
    with archive.open(member_name, "r") as member:
        data = member.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise InvalidEpubError(f"Archive entry '{member_name}' exceeds allowed size.")
    return data


def _parse_xml_safely(xml_bytes: bytes, label: str) -> ET.Element:
    lowered = xml_bytes.lower()
    if b"<!entity" in lowered:
        raise InvalidEpubError(f"Invalid {label}: XML entity declarations are not allowed.")
    try:
        return ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise InvalidEpubError(f"Invalid {label}: unable to parse XML.") from exc


def _normalize_archive_path(raw_path: str, base_dir: str = "") -> str:
    unquoted = urllib.parse.unquote(raw_path).replace("\\", "/").strip()
    if not unquoted or unquoted.startswith("/"):
        raise InvalidEpubError("EPUB contains an invalid internal path.")

    joined = posixpath.join(base_dir, unquoted) if base_dir else unquoted
    normalized = posixpath.normpath(joined)
    if (
        not normalized
        or normalized == "."
        or normalized.startswith("/")
        or normalized == ".."
        or normalized.startswith("../")
    ):
        raise InvalidEpubError("EPUB contains a disallowed path traversal reference.")
    return normalized


def _detect_image_extension(data: bytes, declared_media_type: str | None) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"

    if declared_media_type:
        return MIME_TO_EXTENSION.get(declared_media_type.lower().strip())
    return None


def _find_cover_item(
    manifest_items: dict[str, tuple[str, str, str]],
    metadata_el: ET.Element | None,
) -> tuple[str, str] | None:
    """Return (href, media_type) for the cover image item if present."""
    # EPUB 3: manifest item with properties="cover-image"
    for href, media_type, properties in manifest_items.values():
        if "cover-image" in properties.split():
            return href, media_type

    # EPUB 2: <meta name="cover" content="item-id" />
    if metadata_el is not None:
        for child in metadata_el:
            if _local_name(child.tag) == "meta" and child.attrib.get("name") == "cover":
                cover_id = child.attrib.get("content", "").strip()
                if cover_id and cover_id in manifest_items:
                    href, media_type, _ = manifest_items[cover_id]
                    return href, media_type

    return None


def _extract_cover(
    archive: zipfile.ZipFile,
    namelist: set[str],
    opf_dir: str,
    manifest_items: dict[str, tuple[str, str, str]],
    metadata_el: ET.Element | None,
) -> tuple[bytes | None, str | None]:
    cover_item = _find_cover_item(manifest_items, metadata_el)
    if cover_item is None:
        return None, None

    href, media_type = cover_item
    try:
        cover_path = _normalize_archive_path(href, base_dir=opf_dir)
        if cover_path not in namelist:
            return None, None
        cover_bytes = _read_zip_member_limited(archive, cover_path, MAX_COVER_BYTES)
    except (InvalidEpubError, KeyError, zipfile.BadZipFile, RuntimeError):
        logger.warning("Skipping unreadable EPUB cover entry: %s", href)
        return None, None

    if not cover_bytes:
        return None, None

    # Only accept recognized image formats verified by magic bytes
    extension = _detect_image_extension(cover_bytes, None)
    if extension is None:
        logger.warning("Skipping EPUB cover with unsupported format (%s)", media_type)
        return None, None

    return cover_bytes, extension


_HTML_STRIP_RE = re.compile(r"<(?:script|style)[^>]*>.*?</(?:script|style)>|<[^>]+>", re.DOTALL | re.IGNORECASE)


def _extract_language_sample(
    *,
    archive: zipfile.ZipFile,
    namelist: set[str],
    opf_dir: str,
    manifest_items: dict[str, tuple[str, str, str]],
    spine_idrefs: list[str],
    max_chars: int = 12000,
    max_items: int = 5,
) -> str:
    """Read a lightweight plain-text sample from early spine items for language detection."""
    samples: list[str] = []
    collected = 0
    for idref in spine_idrefs:
        if len(samples) >= max_items or collected >= max_chars:
            break
        entry = manifest_items.get(idref)
        if entry is None:
            logger.warning(
                "Skipping unresolved spine itemref during language detection (idref=%s)",
                idref,
            )
            continue
        href, media_type, _ = entry
        if media_type not in ("application/xhtml+xml", "text/html"):
            continue
        try:
            member_path = _normalize_archive_path(href, base_dir=opf_dir)
            if member_path not in namelist:
                logger.warning(
                    "Skipping missing EPUB content file during language detection (idref=%s, path=%s)",
                    idref,
                    member_path,
                )
                continue
            raw_bytes = _read_zip_member_limited(archive, member_path, 512 * 1024)
        except (InvalidEpubError, KeyError, zipfile.BadZipFile, RuntimeError):
            logger.warning(
                "Skipping unreadable EPUB content file during language detection (idref=%s, href=%s)",
                idref,
                href,
            )
            continue
        decoded = raw_bytes.decode("utf-8", errors="ignore")
        body_match = re.search(r"<body[^>]*>(.*?)</body>", decoded, re.DOTALL | re.IGNORECASE)
        body_html = body_match.group(1) if body_match else decoded
        text = " ".join(_HTML_STRIP_RE.sub(" ", body_html).split())
        if len(text) < 40:
            continue
        snippet = text[: max_chars - collected]
        samples.append(snippet)
        collected += len(snippet)
    return "\n".join(samples)


def _clean_text(value: str | None) -> str | None:
    if not value:
        return None
    collapsed = " ".join(value.split())
    if not collapsed:
        return None
    return collapsed[:MAX_TEXT_LENGTH]


def parse_and_validate_epub(
    data: bytes,
    original_filename: str,
) -> EpubMetadata:
    """Validate EPUB bytes and extract title, author, and optional cover."""
    if not data:
        raise InvalidEpubError("Uploaded file is empty.")

    try:
        archive = zipfile.ZipFile(io.BytesIO(data), "r")
    except zipfile.BadZipFile as exc:
        raise InvalidEpubError("Uploaded file is not a valid EPUB archive.") from exc

    with archive:
        namelist = set(archive.namelist())

        if "mimetype" not in namelist:
            raise InvalidEpubError("Invalid EPUB: missing mimetype entry.")
        mimetype_bytes = _read_zip_member_limited(archive, "mimetype", 256)
        if mimetype_bytes.decode("ascii", errors="ignore").strip() != "application/epub+zip":
            raise InvalidEpubError("Invalid EPUB: unexpected mimetype.")

        if "META-INF/container.xml" not in namelist:
            raise InvalidEpubError("Invalid EPUB: missing META-INF/container.xml.")
        container_bytes = _read_zip_member_limited(
            archive, "META-INF/container.xml", MAX_XML_BYTES
        )
        container_root = _parse_xml_safely(container_bytes, "container.xml")

        opf_raw_path: str | None = None
        for elem in container_root.iter():
            if _local_name(elem.tag) == "rootfile":
                candidate = elem.attrib.get("full-path")
                if candidate:
                    opf_raw_path = candidate
                    break

        if not opf_raw_path:
            raise InvalidEpubError("Invalid EPUB: container.xml does not specify a rootfile.")

        opf_path = _normalize_archive_path(opf_raw_path)
        if opf_path not in namelist:
            raise InvalidEpubError("Invalid EPUB: OPF package document not found.")

        opf_bytes = _read_zip_member_limited(archive, opf_path, MAX_XML_BYTES)
        opf_root = _parse_xml_safely(opf_bytes, "OPF package document")

        metadata_el: ET.Element | None = None
        manifest_items: dict[str, tuple[str, str, str]] = {}

        for child in opf_root:
            name = _local_name(child.tag)
            if name == "metadata":
                metadata_el = child
            elif name == "manifest":
                for item in child:
                    if _local_name(item.tag) == "item":
                        item_id = item.attrib.get("id", "").strip()
                        href = item.attrib.get("href", "").strip()
                        media_type = item.attrib.get("media-type", "").strip()
                        properties = item.attrib.get("properties", "").strip()
                        if item_id and href:
                            manifest_items[item_id] = (href, media_type, properties)

        title: str | None = None
        authors: list[str] = []
        metadata_languages: list[str] = []
        spine_idrefs: list[str] = []

        if metadata_el is not None:
            for child in metadata_el:
                name = _local_name(child.tag)
                if name == "title" and title is None:
                    title = _clean_text(child.text)
                elif name == "creator":
                    author_text = _clean_text(child.text)
                    if author_text:
                        authors.append(author_text)
                elif name == "language":
                    lang_text = _clean_text(child.text)
                    if lang_text:
                        metadata_languages.append(lang_text)

        for child in opf_root:
            if _local_name(child.tag) == "spine":
                for itemref in child:
                    if _local_name(itemref.tag) == "itemref":
                        idref = itemref.attrib.get("idref", "").strip()
                        if idref:
                            spine_idrefs.append(idref)

        fallback_title = _clean_text(Path(original_filename).stem) or "Untitled"
        resolved_title = title or fallback_title
        resolved_author = _clean_text(", ".join(authors)) if authors else None
        raw_metadata_lang = metadata_languages[0] if metadata_languages else None

        opf_dir = posixpath.dirname(opf_path)
        sample_text = _extract_language_sample(
            archive=archive,
            namelist=namelist,
            opf_dir=opf_dir,
            manifest_items=manifest_items,
            spine_idrefs=spine_idrefs,
        )
        detection = detect_language_from_text(
            f"{resolved_title}\n{sample_text}",
            metadata_language=raw_metadata_lang,
        )

        cover_bytes, cover_extension = _extract_cover(
            archive=archive,
            namelist=namelist,
            opf_dir=opf_dir,
            manifest_items=manifest_items,
            metadata_el=metadata_el,
        )

    return EpubMetadata(
        title=resolved_title,
        author=resolved_author,
        cover_bytes=cover_bytes,
        cover_extension=cover_extension,
        metadata_language=raw_metadata_lang,
        detected_language=detection.language_code,
        language_detection_source=detection.source,
    )
