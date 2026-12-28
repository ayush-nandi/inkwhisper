import html.entities
import io
import logging
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass

from app.services.epub import (
    InvalidEpubError,
    _local_name,
    _normalize_archive_path,
    _parse_xml_safely,
    _read_zip_member_limited,
)

logger = logging.getLogger(__name__)

MAX_CHAPTER_XML_BYTES = 5 * 1024 * 1024  # 5 MiB guard per chapter XHTML file
READABLE_MEDIA_TYPES = frozenset({"application/xhtml+xml", "text/html"})

IGNORED_SUBTREE_TAGS = frozenset(
    {"head", "script", "style", "noscript", "svg", "math", "template"}
)

BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tr",
        "ul",
    }
)

_NAMED_ENTITY_RE = re.compile(r"&([a-zA-Z][a-zA-Z0-9]*);")
_XML_BUILTIN_ENTITIES = frozenset({"amp", "lt", "gt", "quot", "apos"})


class CfiResolutionError(Exception):
    """Raised when an EPUB CFI cannot be parsed or resolved reliably."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class _CfiStep:
    index: int
    offset: int | None = None
    assertion: str | None = None


@dataclass(frozen=True)
class ExtractedEpubText:
    text: str
    chapter_href: str
    cfi: str
    chapters_included: int
    characters_extracted: int


@dataclass(frozen=True)
class ExtractedFullBookText:
    text: str
    chapters_included: int
    characters_extracted: int


@dataclass(frozen=True)
class IndexedChapter:
    spine_index: int
    chapter_href: str
    chapter_title: str | None
    text: str


@dataclass(frozen=True)
class ReadingBoundary:
    cfi: str
    spine_index: int
    chapter_href: str
    char_offset: int
    prefix_text: str


@dataclass(frozen=True)
class _ManifestEntry:
    href: str
    media_type: str
    properties: frozenset[str]


def _unescape_cfi(value: str) -> str:
    result: list[str] = []
    i = 0
    while i < len(value):
        if value[i] == "^" and i + 1 < len(value):
            result.append(value[i + 1])
            i += 2
        else:
            result.append(value[i])
            i += 1
    return "".join(result)


def _split_top_level_commas(raw: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    in_bracket = False
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "^" and i + 1 < len(raw):
            buf.append(ch)
            buf.append(raw[i + 1])
            i += 2
            continue
        if ch == "[":
            in_bracket = True
        elif ch == "]":
            in_bracket = False
        elif ch == "," and not in_bracket:
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _parse_steps(path: str, *, allow_final_offset: bool) -> list[_CfiStep]:
    if not path or not path.startswith("/"):
        raise CfiResolutionError("Invalid EPUB CFI path syntax.")

    steps: list[_CfiStep] = []
    pos = 0
    length = len(path)

    while pos < length:
        if path[pos] != "/":
            raise CfiResolutionError("Unexpected character in EPUB CFI path.")
        pos += 1

        num_start = pos
        while pos < length and path[pos].isdigit():
            pos += 1
        if pos == num_start:
            raise CfiResolutionError("Missing step index in EPUB CFI.")
        step_index = int(path[num_start:pos])
        if step_index < 1:
            raise CfiResolutionError("EPUB CFI step index must be >= 1.")

        assertion: str | None = None
        offset: int | None = None

        # Assertions can appear before or after :offset in real-world CFIs.
        while pos < length and path[pos] in ("[", ":", "~", "@"):
            marker = path[pos]
            if marker in ("~", "@"):
                raise CfiResolutionError(
                    "Temporal and spatial EPUB CFI offsets are not supported."
                )
            if marker == "[":
                pos += 1
                buf: list[str] = []
                closed = False
                while pos < length:
                    ch = path[pos]
                    if ch == "^" and pos + 1 < length:
                        buf.append(ch)
                        buf.append(path[pos + 1])
                        pos += 2
                        continue
                    if ch == "]":
                        closed = True
                        pos += 1
                        break
                    buf.append(ch)
                    pos += 1
                if not closed:
                    raise CfiResolutionError("Unterminated assertion bracket in EPUB CFI.")
                raw_assertion = "".join(buf)
                # Keep only id assertions (element steps); ignore text assertions with commas.
                if "," not in raw_assertion and not raw_assertion.startswith(";"):
                    assertion = _unescape_cfi(raw_assertion)
            elif marker == ":":
                pos += 1
                off_start = pos
                while pos < length and path[pos].isdigit():
                    pos += 1
                if pos == off_start:
                    raise CfiResolutionError("Invalid character offset in EPUB CFI.")
                offset = int(path[off_start:pos])

        steps.append(_CfiStep(index=step_index, offset=offset, assertion=assertion))

    if not steps:
        raise CfiResolutionError("EPUB CFI contains no steps.")

    for i, step in enumerate(steps):
        if step.offset is not None:
            if not allow_final_offset or i != len(steps) - 1:
                raise CfiResolutionError(
                    "Character offset is only allowed on the final EPUB CFI step."
                )

    return steps


def _parse_epub_cfi(raw_cfi: str) -> tuple[list[_CfiStep], list[_CfiStep]]:
    """Parse an EPUB CFI into (package_steps, document_steps).

    For range CFIs `epubcfi(parent,start,end)`, uses `parent + start` so
    extraction never extends past the start of the visible range.
    """
    trimmed = raw_cfi.strip()
    if not (trimmed.startswith("epubcfi(") and trimmed.endswith(")")):
        raise CfiResolutionError("Reading location is not a valid epubcfi(...) string.")

    inner = trimmed[len("epubcfi(") : -1].strip()
    if not inner:
        raise CfiResolutionError("EPUB CFI value is empty.")

    range_parts = _split_top_level_commas(inner)
    if len(range_parts) == 3:
        point_inner = f"{range_parts[0]}{range_parts[1]}"
    elif len(range_parts) == 1:
        point_inner = inner
    else:
        raise CfiResolutionError("Unsupported EPUB CFI range syntax.")

    if point_inner.count("!") != 1:
        raise CfiResolutionError(
            "EPUB CFI must contain exactly one '!' indirection step."
        )

    package_path, document_path = point_inner.split("!", 1)
    package_steps = _parse_steps(package_path, allow_final_offset=False)
    document_steps = _parse_steps(document_path, allow_final_offset=True)
    return package_steps, document_steps


def _replace_html_entities(xml_text: str) -> str:
    def _sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in _XML_BUILTIN_ENTITIES:
            return match.group(0)
        codepoint = html.entities.name2codepoint.get(name)
        if codepoint is not None:
            return chr(codepoint)
        return match.group(0)

    return _NAMED_ENTITY_RE.sub(_sub, xml_text)


def _parse_xhtml_safely(raw_bytes: bytes, label: str) -> ET.Element:
    lowered = raw_bytes.lower()
    if b"<!entity" in lowered:
        raise CfiResolutionError(
            f"Invalid {label}: XML entity declarations are not allowed."
        )
    try:
        return ET.fromstring(raw_bytes)
    except ET.ParseError:
        try:
            decoded = raw_bytes.decode("utf-8", errors="strict")
            replaced = _replace_html_entities(decoded)
            return ET.fromstring(replaced)
        except (UnicodeDecodeError, ET.ParseError) as exc:
            raise CfiResolutionError(
                f"Unable to parse chapter XHTML document ({label})."
            ) from exc


def _resolve_spine_item_from_package(
    opf_root: ET.Element,
    package_steps: list[_CfiStep],
) -> tuple[int, str, list[tuple[int, str]]]:
    """Resolve package CFI steps against the OPF XML tree.

    Returns (target_spine_index, target_idref, ordered_spine_entries).
    """
    current = opf_root
    for step in package_steps:
        if step.index % 2 != 0:
            raise CfiResolutionError(
                "EPUB CFI package path must reference XML elements."
            )
        child_idx = (step.index // 2) - 1
        children = list(current)
        if child_idx < 0 or child_idx >= len(children):
            raise CfiResolutionError(
                "EPUB CFI package path is out of range for this book."
            )
        candidate = children[child_idx]
        if step.assertion and candidate.attrib.get("id") != step.assertion:
            raise CfiResolutionError(
                "EPUB CFI package identifier does not match this book."
            )
        current = candidate

    if _local_name(current.tag) != "itemref":
        raise CfiResolutionError(
            "EPUB CFI does not point to a spine itemref element."
        )

    target_idref = current.attrib.get("idref", "").strip()
    if not target_idref:
        raise CfiResolutionError("Referenced spine itemref has no idref.")

    spine_el: ET.Element | None = None
    for child in opf_root:
        if _local_name(child.tag) == "spine":
            spine_el = child
            break

    if spine_el is None:
        raise CfiResolutionError("EPUB OPF document has no spine element.")

    ordered_spine: list[tuple[int, str]] = []
    target_spine_index: int | None = None
    idx = 0
    for child in spine_el:
        if _local_name(child.tag) != "itemref":
            continue
        idref = child.attrib.get("idref", "").strip()
        if child is current:
            target_spine_index = idx
        ordered_spine.append((idx, idref))
        idx += 1

    if target_spine_index is None:
        raise CfiResolutionError("Resolved CFI element is not in the EPUB spine.")

    return target_spine_index, target_idref, ordered_spine


def _resolve_document_target(
    root: ET.Element,
    document_steps: list[_CfiStep],
) -> tuple[list[int], int | None, int | None]:
    """Validate document CFI steps against the XHTML DOM tree.

    Returns (child_index_path, target_text_slot, target_char_offset).
    - If target_text_slot is None: stop strictly before the element at child_index_path.
    - If target_text_slot is an int: stop inside the element at child_index_path
      at the given text slot (0 = el.text, k = children[k-1].tail) and char offset.
    """
    current = root
    child_path: list[int] = []

    for i, step in enumerate(document_steps):
        is_last = i == len(document_steps) - 1
        children = list(current)

        if step.index % 2 == 0:
            child_idx = (step.index // 2) - 1
            if child_idx < 0 or child_idx >= len(children):
                raise CfiResolutionError(
                    "EPUB CFI element step is out of range for the chapter."
                )
            candidate = children[child_idx]
            if step.assertion and candidate.attrib.get("id") != step.assertion:
                raise CfiResolutionError(
                    "EPUB CFI element identifier does not match the chapter."
                )
            child_path.append(child_idx)
            current = candidate
        else:
            if not is_last:
                raise CfiResolutionError(
                    "EPUB CFI text node step may only appear at the end of the path."
                )
            text_slot = step.index // 2
            if text_slot > len(children):
                raise CfiResolutionError(
                    "EPUB CFI text step is out of range for the chapter."
                )
            text_value = (
                current.text if text_slot == 0 else children[text_slot - 1].tail
            ) or ""
            if step.offset is not None and (
                step.offset < 0 or step.offset > len(text_value)
            ):
                raise CfiResolutionError(
                    "EPUB CFI character offset is out of range for the text node."
                )
            return child_path, text_slot, step.offset

    return child_path, None, None


def _emit_full_element_text(el: ET.Element, out: list[str]) -> None:
    tag = _local_name(el.tag).lower()
    if tag in IGNORED_SUBTREE_TAGS:
        return

    is_block = tag in BLOCK_TAGS
    if is_block:
        out.append("\n\n")

    if el.text:
        out.append(el.text)

    for child in el:
        _emit_full_element_text(child, out)
        if child.tail:
            out.append(child.tail)

    if is_block:
        out.append("\n\n")


def _emit_prefix_text(
    el: ET.Element,
    path: list[int],
    text_slot: int | None,
    char_offset: int | None,
    out: list[str],
    *,
    depth: int = 0,
    inside_ignored: bool = False,
) -> None:
    """Emit readable text of `el` strictly before the resolved CFI position."""
    tag = _local_name(el.tag).lower()
    ignored = inside_ignored or tag in IGNORED_SUBTREE_TAGS
    is_block = not ignored and tag in BLOCK_TAGS

    if is_block:
        out.append("\n\n")

    children = list(el)

    # Case 1: The stop target is a text node directly inside this element.
    if depth == len(path) and text_slot is not None:
        if text_slot == 0:
            if not ignored and el.text and char_offset is not None:
                out.append(el.text[:char_offset])
            return

        if not ignored and el.text:
            out.append(el.text)

        for child_idx in range(text_slot):
            child = children[child_idx]
            if not ignored:
                _emit_full_element_text(child, out)
            if child_idx < text_slot - 1:
                if not ignored and child.tail:
                    out.append(child.tail)
            else:
                if not ignored and child.tail and char_offset is not None:
                    out.append(child.tail[:char_offset])
        return

    # Case 2: The stop target is inside or right before child at path[depth].
    target_child_idx = path[depth]
    if not ignored and el.text:
        out.append(el.text)

    for child_idx in range(target_child_idx):
        child = children[child_idx]
        if not ignored:
            _emit_full_element_text(child, out)
        if not ignored and child.tail:
            out.append(child.tail)

    # If the target IS this child element itself (no deeper path and no text slot),
    # stop strictly before entering it.
    if depth == len(path) - 1 and text_slot is None:
        return

    _emit_prefix_text(
        children[target_child_idx],
        path,
        text_slot,
        char_offset,
        out,
        depth=depth + 1,
        inside_ignored=ignored,
    )


def _normalize_readable_text(raw: str) -> str:
    # Normalize line endings and collapse spaces inside each paragraph.
    paragraphs: list[str] = []
    for block in re.split(r"\n{2,}", raw.replace("\r\n", "\n").replace("\r", "\n")):
        collapsed = " ".join(block.split())
        if collapsed:
            paragraphs.append(collapsed)
    return "\n\n".join(paragraphs)


def _is_readable_story_entry(entry: _ManifestEntry) -> bool:
    if entry.media_type not in READABLE_MEDIA_TYPES:
        return False
    if "nav" in entry.properties:
        return False
    return True


def extract_text_up_to_cfi(epub_bytes: bytes, cfi: str) -> ExtractedEpubText:
    """Extract readable EPUB text in spine reading order strictly up to `cfi`.

    Raises CfiResolutionError whenever the CFI cannot be resolved reliably
    against the actual EPUB package/document tree. Never falls back to a
    full chapter or book.
    """
    package_steps, document_steps = _parse_epub_cfi(cfi)

    try:
        archive = zipfile.ZipFile(io.BytesIO(epub_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise CfiResolutionError("Stored EPUB archive could not be opened.") from exc

    with archive:
        namelist = set(archive.namelist())
        if "META-INF/container.xml" not in namelist:
            raise CfiResolutionError("EPUB is missing META-INF/container.xml.")

        try:
            container_bytes = _read_zip_member_limited(
                archive, "META-INF/container.xml", MAX_CHAPTER_XML_BYTES
            )
            container_root = _parse_xml_safely(container_bytes, "container.xml")
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        opf_raw_path: str | None = None
        for elem in container_root.iter():
            if _local_name(elem.tag) == "rootfile":
                candidate = elem.attrib.get("full-path")
                if candidate:
                    opf_raw_path = candidate
                    break

        if not opf_raw_path:
            raise CfiResolutionError("EPUB container.xml does not specify a rootfile.")

        try:
            opf_path = _normalize_archive_path(opf_raw_path)
            if opf_path not in namelist:
                raise CfiResolutionError("EPUB OPF package document not found.")
            opf_bytes = _read_zip_member_limited(archive, opf_path, MAX_CHAPTER_XML_BYTES)
            opf_root = _parse_xml_safely(opf_bytes, "OPF package document")
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        manifest: dict[str, _ManifestEntry] = {}
        linear_flags: dict[int, bool] = {}

        spine_el: ET.Element | None = None
        for child in opf_root:
            name = _local_name(child.tag)
            if name == "manifest":
                for item in child:
                    if _local_name(item.tag) == "item":
                        item_id = item.attrib.get("id", "").strip()
                        href = item.attrib.get("href", "").strip()
                        media_type = item.attrib.get("media-type", "").strip().lower()
                        props = frozenset(
                            p.strip().lower()
                            for p in item.attrib.get("properties", "").split()
                            if p.strip()
                        )
                        if item_id and href:
                            manifest[item_id] = _ManifestEntry(
                                href=href,
                                media_type=media_type,
                                properties=props,
                            )
            elif name == "spine":
                spine_el = child

        if spine_el is not None:
            s_idx = 0
            for child in spine_el:
                if _local_name(child.tag) == "itemref":
                    linear_attr = child.attrib.get("linear", "yes").strip().lower()
                    linear_flags[s_idx] = linear_attr != "no"
                    s_idx += 1

        target_spine_index, target_idref, ordered_spine = _resolve_spine_item_from_package(
            opf_root, package_steps
        )
        if target_idref not in manifest:
            raise CfiResolutionError(
                "EPUB CFI references a spine item missing from the manifest."
            )

        opf_dir = posixpath.dirname(opf_path)
        target_entry = manifest[target_idref]
        try:
            target_archive_path = _normalize_archive_path(
                target_entry.href, base_dir=opf_dir
            )
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        if target_archive_path not in namelist:
            raise CfiResolutionError(
                "EPUB CFI target chapter file was not found in the archive."
            )

        if target_entry.media_type not in READABLE_MEDIA_TYPES:
            raise CfiResolutionError(
                "Saved reading location does not point to a readable XHTML chapter."
            )

        try:
            target_bytes = _read_zip_member_limited(
                archive, target_archive_path, MAX_CHAPTER_XML_BYTES
            )
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        target_root = _parse_xhtml_safely(target_bytes, target_entry.href)
        doc_path, text_slot, char_offset = _resolve_document_target(
            target_root, document_steps
        )

        sections: list[str] = []

        # 1. Include all readable linear spine items strictly before the target chapter.
        for spine_idx, idref in ordered_spine:
            if spine_idx >= target_spine_index:
                break
            if not linear_flags.get(spine_idx, True):
                continue
            entry = manifest.get(idref)
            if entry is None:
                logger.warning(
                    "Skipping unresolved spine itemref missing from manifest (spine_index=%d, idref=%s)",
                    spine_idx,
                    idref,
                )
                continue
            if not _is_readable_story_entry(entry):
                continue
            try:
                chapter_path = _normalize_archive_path(entry.href, base_dir=opf_dir)
                if chapter_path not in namelist:
                    logger.warning(
                        "Skipping missing EPUB archive member (spine_index=%d, idref=%s, path=%s)",
                        spine_idx,
                        idref,
                        chapter_path,
                    )
                    continue
                chapter_bytes = _read_zip_member_limited(
                    archive, chapter_path, MAX_CHAPTER_XML_BYTES
                )
                chapter_root = _parse_xhtml_safely(chapter_bytes, entry.href)
            except (InvalidEpubError, CfiResolutionError) as exc:
                logger.warning(
                    "Skipping unreadable EPUB chapter (spine_index=%d, idref=%s, href=%s, error=%s)",
                    spine_idx,
                    idref,
                    entry.href,
                    getattr(exc, "message", str(exc)),
                )
                continue

            chunks: list[str] = []
            _emit_full_element_text(chapter_root, chunks)
            normalized = _normalize_readable_text("".join(chunks))
            if normalized:
                sections.append(normalized)

        # 2. Include only the prefix of the target chapter strictly up to the CFI.
        if "nav" not in target_entry.properties:
            prefix_chunks: list[str] = []
            _emit_prefix_text(
                target_root,
                doc_path,
                text_slot,
                char_offset,
                prefix_chunks,
            )
            prefix_text = _normalize_readable_text("".join(prefix_chunks))
            if prefix_text:
                sections.append(prefix_text)

    combined = "\n\n".join(sections)
    return ExtractedEpubText(
        text=combined,
        chapter_href=target_entry.href,
        cfi=cfi.strip(),
        chapters_included=len(sections),
        characters_extracted=len(combined),
    )


def extract_full_book_text(epub_bytes: bytes) -> ExtractedFullBookText:
    """Extract all readable story text in EPUB spine reading order.

    Excludes navigation documents, non-linear spine items, non-XHTML resources,
    and non-readable subtrees (head, script, style, svg, etc.).
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(epub_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise CfiResolutionError("Stored EPUB archive could not be opened.") from exc

    with archive:
        namelist = set(archive.namelist())
        if "META-INF/container.xml" not in namelist:
            raise CfiResolutionError("EPUB is missing META-INF/container.xml.")

        try:
            container_bytes = _read_zip_member_limited(
                archive, "META-INF/container.xml", MAX_CHAPTER_XML_BYTES
            )
            container_root = _parse_xml_safely(container_bytes, "container.xml")
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        opf_raw_path: str | None = None
        for elem in container_root.iter():
            if _local_name(elem.tag) == "rootfile":
                candidate = elem.attrib.get("full-path")
                if candidate:
                    opf_raw_path = candidate
                    break

        if not opf_raw_path:
            raise CfiResolutionError("EPUB container.xml does not specify a rootfile.")

        try:
            opf_path = _normalize_archive_path(opf_raw_path)
            if opf_path not in namelist:
                raise CfiResolutionError("EPUB OPF package document not found.")
            opf_bytes = _read_zip_member_limited(archive, opf_path, MAX_CHAPTER_XML_BYTES)
            opf_root = _parse_xml_safely(opf_bytes, "OPF package document")
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        manifest: dict[str, _ManifestEntry] = {}
        ordered_spine: list[tuple[str, bool]] = []

        for child in opf_root:
            name = _local_name(child.tag)
            if name == "manifest":
                for item in child:
                    if _local_name(item.tag) == "item":
                        item_id = item.attrib.get("id", "").strip()
                        href = item.attrib.get("href", "").strip()
                        media_type = item.attrib.get("media-type", "").strip().lower()
                        props = frozenset(
                            p.strip().lower()
                            for p in item.attrib.get("properties", "").split()
                            if p.strip()
                        )
                        if item_id and href:
                            manifest[item_id] = _ManifestEntry(
                                href=href,
                                media_type=media_type,
                                properties=props,
                            )
            elif name == "spine":
                for itemref in child:
                    if _local_name(itemref.tag) == "itemref":
                        idref = itemref.attrib.get("idref", "").strip()
                        linear = itemref.attrib.get("linear", "yes").strip().lower() != "no"
                        if idref:
                            ordered_spine.append((idref, linear))

        opf_dir = posixpath.dirname(opf_path)
        sections: list[str] = []

        for spine_idx, (idref, is_linear) in enumerate(ordered_spine):
            if not is_linear:
                continue
            entry = manifest.get(idref)
            if entry is None:
                logger.warning(
                    "Skipping unresolved spine itemref missing from manifest (spine_index=%d, idref=%s)",
                    spine_idx,
                    idref,
                )
                continue
            if not _is_readable_story_entry(entry):
                continue
            try:
                chapter_path = _normalize_archive_path(entry.href, base_dir=opf_dir)
                if chapter_path not in namelist:
                    logger.warning(
                        "Skipping missing EPUB archive member (spine_index=%d, idref=%s, path=%s)",
                        spine_idx,
                        idref,
                        chapter_path,
                    )
                    continue
                chapter_bytes = _read_zip_member_limited(
                    archive, chapter_path, MAX_CHAPTER_XML_BYTES
                )
                chapter_root = _parse_xhtml_safely(chapter_bytes, entry.href)
            except (InvalidEpubError, CfiResolutionError) as exc:
                logger.warning(
                    "Skipping unreadable EPUB chapter (spine_index=%d, idref=%s, href=%s, error=%s)",
                    spine_idx,
                    idref,
                    entry.href,
                    getattr(exc, "message", str(exc)),
                )
                continue

            chunks: list[str] = []
            _emit_full_element_text(chapter_root, chunks)
            normalized = _normalize_readable_text("".join(chunks))
            if normalized:
                sections.append(normalized)

    if not sections:
        raise CfiResolutionError("No readable story text found in this EPUB.")

    combined = "\n\n".join(sections)
    return ExtractedFullBookText(
        text=combined,
        chapters_included=len(sections),
        characters_extracted=len(combined),
    )


def _normalize_nav_href(raw_href: str, *, base_dir: str) -> str:
    """Normalize a TOC/NCX href relative to OPF directory without fragment."""
    no_frag = raw_href.split("#", 1)[0].strip()
    if not no_frag:
        return ""
    try:
        return _normalize_archive_path(no_frag, base_dir=base_dir).lower()
    except InvalidEpubError:
        return no_frag.lstrip("./").lstrip("/").lower()


def _extract_toc_titles(
    archive: zipfile.ZipFile,
    namelist: set[str],
    opf_dir: str,
    manifest: dict[str, _ManifestEntry],
) -> dict[str, str]:
    """Extract best-effort chapter titles from EPUB 3 nav or EPUB 2 NCX."""
    titles: dict[str, str] = {}

    # 1. Prefer EPUB 3 nav document.
    for entry in manifest.values():
        if "nav" not in entry.properties or entry.media_type not in READABLE_MEDIA_TYPES:
            continue
        try:
            nav_path = _normalize_archive_path(entry.href, base_dir=opf_dir)
            if nav_path not in namelist:
                continue
            nav_bytes = _read_zip_member_limited(archive, nav_path, MAX_CHAPTER_XML_BYTES)
            nav_root = _parse_xhtml_safely(nav_bytes, entry.href)
            nav_dir = posixpath.dirname(nav_path)
            for elem in nav_root.iter():
                if _local_name(elem.tag) == "a":
                    href = elem.attrib.get("href", "").strip()
                    label = " ".join("".join(elem.itertext()).split())
                    if href and label:
                        key = _normalize_nav_href(href, base_dir=nav_dir)
                        if key and key not in titles:
                            titles[key] = label[:500]
        except (InvalidEpubError, CfiResolutionError):
            continue

    # 2. Fall back to EPUB 2 NCX when available.
    if not titles:
        for entry in manifest.values():
            if entry.media_type != "application/x-dtbncx+xml":
                continue
            try:
                ncx_path = _normalize_archive_path(entry.href, base_dir=opf_dir)
                if ncx_path not in namelist:
                    continue
                ncx_bytes = _read_zip_member_limited(archive, ncx_path, MAX_CHAPTER_XML_BYTES)
                ncx_root = _parse_xml_safely(ncx_bytes, entry.href)
                ncx_dir = posixpath.dirname(ncx_path)
                for nav_point in ncx_root.iter():
                    if _local_name(nav_point.tag) != "navPoint":
                        continue
                    label_text = ""
                    src_href = ""
                    for child in nav_point:
                        cname = _local_name(child.tag)
                        if cname == "navLabel":
                            for sub in child:
                                if _local_name(sub.tag) == "text" and sub.text:
                                    label_text = " ".join(sub.text.split())
                        elif cname == "content":
                            src_href = child.attrib.get("src", "").strip()
                    if src_href and label_text:
                        key = _normalize_nav_href(src_href, base_dir=ncx_dir)
                        if key and key not in titles:
                            titles[key] = label_text[:500]
            except (InvalidEpubError, CfiResolutionError):
                continue

    return titles


def _extract_heading_title(chapter_root: ET.Element) -> str | None:
    """Best-effort heading from the chapter itself (h1/h2/h3)."""
    for target_tag in ("h1", "h2", "h3"):
        for elem in chapter_root.iter():
            if _local_name(elem.tag) == target_tag:
                label = " ".join("".join(elem.itertext()).split())
                if label:
                    return label[:500]
    return None


def extract_indexed_chapters(epub_bytes: bytes) -> list[IndexedChapter]:
    """Extract readable linear EPUB chapters with exact spine indices and titles."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(epub_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise CfiResolutionError("Stored EPUB archive could not be opened.") from exc

    with archive:
        namelist = set(archive.namelist())
        if "META-INF/container.xml" not in namelist:
            raise CfiResolutionError("EPUB is missing META-INF/container.xml.")

        try:
            container_bytes = _read_zip_member_limited(
                archive, "META-INF/container.xml", MAX_CHAPTER_XML_BYTES
            )
            container_root = _parse_xml_safely(container_bytes, "container.xml")
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        opf_raw_path: str | None = None
        for elem in container_root.iter():
            if _local_name(elem.tag) == "rootfile":
                candidate = elem.attrib.get("full-path")
                if candidate:
                    opf_raw_path = candidate
                    break

        if not opf_raw_path:
            raise CfiResolutionError("EPUB container.xml does not specify a rootfile.")

        try:
            opf_path = _normalize_archive_path(opf_raw_path)
            if opf_path not in namelist:
                raise CfiResolutionError("EPUB OPF package document not found.")
            opf_bytes = _read_zip_member_limited(archive, opf_path, MAX_CHAPTER_XML_BYTES)
            opf_root = _parse_xml_safely(opf_bytes, "OPF package document")
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        manifest: dict[str, _ManifestEntry] = {}
        ordered_spine: list[tuple[int, str, bool]] = []

        for child in opf_root:
            name = _local_name(child.tag)
            if name == "manifest":
                for item in child:
                    if _local_name(item.tag) == "item":
                        item_id = item.attrib.get("id", "").strip()
                        href = item.attrib.get("href", "").strip()
                        media_type = item.attrib.get("media-type", "").strip().lower()
                        props = frozenset(
                            p.strip().lower()
                            for p in item.attrib.get("properties", "").split()
                            if p.strip()
                        )
                        if item_id and href:
                            manifest[item_id] = _ManifestEntry(
                                href=href,
                                media_type=media_type,
                                properties=props,
                            )
            elif name == "spine":
                s_idx = 0
                for itemref in child:
                    if _local_name(itemref.tag) == "itemref":
                        idref = itemref.attrib.get("idref", "").strip()
                        linear = itemref.attrib.get("linear", "yes").strip().lower() != "no"
                        if idref:
                            ordered_spine.append((s_idx, idref, linear))
                        s_idx += 1

        opf_dir = posixpath.dirname(opf_path)
        toc_titles = _extract_toc_titles(archive, namelist, opf_dir, manifest)
        chapters: list[IndexedChapter] = []

        for spine_idx, idref, is_linear in ordered_spine:
            if not is_linear:
                continue
            entry = manifest.get(idref)
            if entry is None:
                logger.warning(
                    "Skipping unresolved spine itemref missing from manifest (spine_index=%d, idref=%s)",
                    spine_idx,
                    idref,
                )
                continue
            if not _is_readable_story_entry(entry):
                continue
            try:
                chapter_path = _normalize_archive_path(entry.href, base_dir=opf_dir)
                if chapter_path not in namelist:
                    logger.warning(
                        "Skipping missing EPUB archive member (spine_index=%d, idref=%s, path=%s)",
                        spine_idx,
                        idref,
                        chapter_path,
                    )
                    continue
                chapter_bytes = _read_zip_member_limited(
                    archive, chapter_path, MAX_CHAPTER_XML_BYTES
                )
                chapter_root = _parse_xhtml_safely(chapter_bytes, entry.href)
            except (InvalidEpubError, CfiResolutionError) as exc:
                logger.warning(
                    "Skipping unreadable EPUB chapter (spine_index=%d, idref=%s, href=%s, error=%s)",
                    spine_idx,
                    idref,
                    entry.href,
                    getattr(exc, "message", str(exc)),
                )
                continue

            chunks: list[str] = []
            _emit_full_element_text(chapter_root, chunks)
            normalized = _normalize_readable_text("".join(chunks))
            if not normalized:
                continue

            norm_key = chapter_path.lower()
            title = toc_titles.get(norm_key) or _extract_heading_title(chapter_root)
            chapters.append(
                IndexedChapter(
                    spine_index=spine_idx,
                    chapter_href=entry.href,
                    chapter_title=title,
                    text=normalized,
                )
            )

        return chapters


def resolve_reading_boundary(epub_bytes: bytes, cfi: str) -> ReadingBoundary:
    """Resolve an EPUB CFI to exact (spine_index, chapter_href, char_offset, prefix_text).

    Uses the exact same package/document resolution and text normalization as
    `extract_indexed_chapters` so chunk spoiler boundaries cannot drift.
    """
    package_steps, document_steps = _parse_epub_cfi(cfi)

    try:
        archive = zipfile.ZipFile(io.BytesIO(epub_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise CfiResolutionError("Stored EPUB archive could not be opened.") from exc

    with archive:
        namelist = set(archive.namelist())
        if "META-INF/container.xml" not in namelist:
            raise CfiResolutionError("EPUB is missing META-INF/container.xml.")

        try:
            container_bytes = _read_zip_member_limited(
                archive, "META-INF/container.xml", MAX_CHAPTER_XML_BYTES
            )
            container_root = _parse_xml_safely(container_bytes, "container.xml")
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        opf_raw_path: str | None = None
        for elem in container_root.iter():
            if _local_name(elem.tag) == "rootfile":
                candidate = elem.attrib.get("full-path")
                if candidate:
                    opf_raw_path = candidate
                    break

        if not opf_raw_path:
            raise CfiResolutionError("EPUB container.xml does not specify a rootfile.")

        try:
            opf_path = _normalize_archive_path(opf_raw_path)
            if opf_path not in namelist:
                raise CfiResolutionError("EPUB OPF package document not found.")
            opf_bytes = _read_zip_member_limited(archive, opf_path, MAX_CHAPTER_XML_BYTES)
            opf_root = _parse_xml_safely(opf_bytes, "OPF package document")
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        manifest: dict[str, _ManifestEntry] = {}
        for child in opf_root:
            if _local_name(child.tag) == "manifest":
                for item in child:
                    if _local_name(item.tag) == "item":
                        item_id = item.attrib.get("id", "").strip()
                        href = item.attrib.get("href", "").strip()
                        media_type = item.attrib.get("media-type", "").strip().lower()
                        props = frozenset(
                            p.strip().lower()
                            for p in item.attrib.get("properties", "").split()
                            if p.strip()
                        )
                        if item_id and href:
                            manifest[item_id] = _ManifestEntry(
                                href=href,
                                media_type=media_type,
                                properties=props,
                            )

        target_spine_index, target_idref, _ = _resolve_spine_item_from_package(
            opf_root, package_steps
        )
        if target_idref not in manifest:
            raise CfiResolutionError(
                "EPUB CFI references a spine item missing from the manifest."
            )

        opf_dir = posixpath.dirname(opf_path)
        target_entry = manifest[target_idref]
        try:
            target_archive_path = _normalize_archive_path(
                target_entry.href, base_dir=opf_dir
            )
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        if target_archive_path not in namelist:
            raise CfiResolutionError(
                "EPUB CFI target chapter file was not found in the archive."
            )

        if target_entry.media_type not in READABLE_MEDIA_TYPES:
            raise CfiResolutionError(
                "Saved reading location does not point to a readable XHTML chapter."
            )

        try:
            target_bytes = _read_zip_member_limited(
                archive, target_archive_path, MAX_CHAPTER_XML_BYTES
            )
        except InvalidEpubError as exc:
            raise CfiResolutionError(exc.message) from exc

        target_root = _parse_xhtml_safely(target_bytes, target_entry.href)
        doc_path, text_slot, char_offset = _resolve_document_target(
            target_root, document_steps
        )

        if "nav" in target_entry.properties:
            prefix_text = ""
        else:
            prefix_chunks: list[str] = []
            _emit_prefix_text(
                target_root,
                doc_path,
                text_slot,
                char_offset,
                prefix_chunks,
            )
            prefix_text = _normalize_readable_text("".join(prefix_chunks))

    return ReadingBoundary(
        cfi=cfi.strip(),
        spine_index=target_spine_index,
        chapter_href=target_entry.href,
        char_offset=len(prefix_text),
        prefix_text=prefix_text,
    )
