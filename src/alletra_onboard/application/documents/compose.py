"""As-built document composer (SPEC-032 R3–R4, ADR 0034).

Loads the bundled HPE Graphik R4 template (or an explicit override), stamps deterministic core
properties from ``snapshot.generated_at``, prepares the R4 cover page and headers/footers, runs
each chapter renderer in order, applies smart page breaks, appends the approved legal block, and
returns the finished ``.docx`` bytes and warnings. Touches no device and never reads the system
clock.
"""

from __future__ import annotations

import io
import os
import re
import sys
import zipfile
from datetime import UTC
from functools import partial
from pathlib import Path
from types import EllipsisType
from xml.etree import ElementTree as ET

import docx
import structlog
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_para,
    renumber_table_captions,
    xml_of,
)
from alletra_onboard.application.documents.asbuilt_replication_runbook import (
    render_appendix_and_signoff,
)
from alletra_onboard.application.documents.chapters import CHAPTERS
from alletra_onboard.application.documents.chapters.template_sections import remove_heading_section
from alletra_onboard.application.documents.r4_template import (
    add_r4_cover,
    append_r4_legal,
    clear_r4_instructions,
    is_r4_template,
    set_r4_header_footer,
)
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.domain.asbuilt import (
    CH_ARRAY_CONFIG,
    CH_FRONT_MATTER,
    CH_HEALTH,
    CH_INVENTORY,
    DocumentKind,
    DocumentPlan,
)

_log = structlog.get_logger(__name__)

_PLACEHOLDER_TO_FIELD: dict[str, str] = {
    "<Customer Name>": "customer",
    "<Site Location>": "site",
    "<Application/Workload>": "application_workload",
    "<Purpose of using Block storage>": "purpose",
}
_PLACEHOLDER = re.compile(r"<[^<>]{1,60}>")
_COVER_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"Initialization document", re.IGNORECASE),
    re.compile(r"Initialization As Built", re.IGNORECASE),
)

_TEMPLATE_SECTIONS: tuple[tuple[str, str], ...] = (
    (CH_ARRAY_CONFIG, "alletra configuration"),
    (CH_INVENTORY, "inventory"),
    (CH_HEALTH, "checkhealth"),
)

# Major standalone chapters that logically start on a fresh page after preceding tables/figures.
# Short sections (Proprietary notice, Alletra configuration right below Executive summary,
# Status at handover, File service, Snapshots, Monitoring, Failover validation, Sign-off) flow
# naturally without wasting half-empty pages.
_NEW_PAGE_HEADINGS: frozenset[str] = frozenset({
    "hpe greenlake for block hardware inventory",
    "hpe greenlake for block checkhealth report",
    "san fabric",
    "san zoning",
    "storage provisioning",
    "hpe alletra storage mp b10000 architecture",
    "remote copy configuration",
    "cli configuration reference",
    "operational runbook — failover, failback and group management",
    "appendix a — reference guides",
})

_FRONT_MATTER_HEADINGS: frozenset[str] = frozenset({
    "document revision history",
    "proprietary notice",
})


def _resource_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", ".")) / "alletra_onboard" / "resources"
    return Path(__file__).resolve().parents[2] / "resources"


def default_template() -> Path | None:
    """The as-built template: explicit env override, bundled R4 dotx/docx, drop-in templates/, or None."""
    env = os.environ.get("ALLETRA_ASBUILT_TEMPLATE")
    if env and Path(env).is_file():
        return Path(env)
    rd = _resource_dir()
    for name in ("asbuilt_template.dotx", "asbuilt_template.docx"):
        if (rd / name).is_file():
            return rd / name
    bases = [Path.cwd()]
    if getattr(sys, "argv", None) and sys.argv[0]:
        bases.append(Path(sys.argv[0]).resolve().parent)
    for base in bases:
        for name in ("asbuilt_template.dotx", "asbuilt_template.docx"):
            if (base / "templates" / name).is_file():
                return base / "templates" / name
    return None


def _load_document(template: str | Path | None):
    if template is None:
        return docx.Document()
    template = Path(template)
    with zipfile.ZipFile(template) as zin:
        ct_bytes = zin.read("[Content_Types].xml")
        if b"wordprocessingml.template.main+xml" in ct_bytes:
                ct = ct_bytes.decode("utf-8").replace(
                    "wordprocessingml.template.main+xml", "wordprocessingml.document.main+xml",
                )
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
                    for item in zin.namelist():
                        zout.writestr(item, ct.encode("utf-8") if item == "[Content_Types].xml" else zin.read(item))
                buf.seek(0)
                return docx.Document(buf)
    return docx.Document(str(template))


def _text_parts(doc):
    """Yield XML roots for body and every owned section header/footer without private attribute access."""
    yield doc.element.body
    for section in doc.sections:
        for attr in (
            "first_page_header", "header", "even_page_header",
            "first_page_footer", "footer", "even_page_footer",
        ):
            try:
                part = getattr(section, attr)
                if part.is_linked_to_previous:
                    continue
                if part.paragraphs:
                    yield xml_of(part.paragraphs[0]).getparent()
            except (AttributeError, KeyError, ValueError) as exc:
                _log.debug("docx_part_unreadable", error=str(exc))


def _placeholder_key(text: str) -> str:
    return re.sub(r"\s+", "", text.strip().strip("<>")).lower()


_FIELD_BY_KEY: dict[str, str] = {
    _placeholder_key(p): field for p, field in _PLACEHOLDER_TO_FIELD.items()
}


def _placeholder_value(data: AsBuiltSnapshot, match) -> str:
    field = _FIELD_BY_KEY.get(_placeholder_key(match.group(0)))
    if field:
        value = getattr(data, field, "")
        if value:
            return value
    return match.group(0)


def _replace_in_paragraph(para, value_for) -> bool:
    nodes = list(para.iter(qn("w:t")))
    if len(nodes) < 2:
        return False
    joined = "".join(n.text or "" for n in nodes)
    if "<" not in joined:
        return False
    if not any(_placeholder_key(m) in _FIELD_BY_KEY for m in _PLACEHOLDER.findall(joined)):
        return False
    replaced = _PLACEHOLDER.sub(value_for, joined)
    if replaced == joined:
        return False
    nodes[0].text = replaced
    for extra in nodes[1:]:
        extra.text = ""
    return True


def _fill_placeholders(doc, data: AsBuiltSnapshot) -> int:
    filled = 0
    replace = partial(_placeholder_value, data)
    for part in _text_parts(doc):
        for node in part.iter(qn("w:t")):
            if node.text and "<" in node.text:
                replaced = _PLACEHOLDER.sub(replace, node.text)
                if replaced != node.text:
                    node.text = replaced
                    filled += 1
        for para in part.iter(qn("w:p")):
            if _replace_in_paragraph(para, replace):
                filled += 1
    return filled


def _set_cover_title(doc, title: str) -> None:
    """Update the template's cover title and first-page header to name this document's stage (R3)."""
    for part in _text_parts(doc):
        for para in part.iter(qn("w:p")):
            nodes = list(para.iter(qn("w:t")))
            if not nodes:
                continue
            joined = "".join(n.text or "" for n in nodes)
            updated = joined
            for pat in _COVER_TITLE_PATTERNS:
                updated = pat.sub(title, updated)
            if updated != joined:
                nodes[0].text = updated
                for extra in nodes[1:]:
                    extra.text = ""


def _remaining_placeholders(doc) -> list[str]:
    found: list[str] = []
    for part in _text_parts(doc):
        for para in part.iter(qn("w:p")):
            joined = "".join(n.text or "" for n in para.iter(qn("w:t")))
            for match in _PLACEHOLDER.findall(joined):
                if match not in found:
                    found.append(match)
    return found


def _set_core_properties(doc, plan: DocumentPlan, snapshot: AsBuiltSnapshot) -> None:
    """Stamp deterministic document metadata strictly from snapshot.generated_at (no clock)."""
    ts = snapshot.generated_at
    if ts.tzinfo is not None:
        ts = ts.astimezone(UTC).replace(tzinfo=None)
    props = doc.core_properties
    props.title = plan.title
    props.author = "HPE Alletra Storage MP Onboarding Tool"
    props.last_modified_by = "HPE Alletra Storage MP Onboarding Tool"
    props.created = ts
    props.modified = ts
    props.last_printed = ts
    props.revision = 1


def _update_fields_on_open(doc) -> None:
    settings = doc.settings.element
    if settings.find(qn("w:updateFields")) is None:
        el = OxmlElement("w:updateFields")
        el.set(qn("w:val"), "true")
        settings.append(el)


def _cover_subtitle(plan: DocumentPlan, snapshot: AsBuiltSnapshot) -> str:
    """Subtitle line on the R4 cover page: product family, customer, site, and array identity."""
    parts = ["HPE Alletra Storage MP B10000"]
    parts.append(snapshot.customer or "<Customer Name>")
    parts.append(snapshot.site or "<Site Location>")
    if snapshot.name:
        parts.append(snapshot.name)
    elif snapshot.serial_no:
        parts.append(snapshot.serial_no)
    if plan.kind == DocumentKind.REPLICATION:
        parts[0] = "HPE Alletra Storage MP B10000 — Remote Copy"
    return " · ".join(parts)


def _add_r4_executive_summary(doc, plan: DocumentPlan, snapshot: AsBuiltSnapshot) -> None:
    """Add a concise stage-specific Executive summary for Initialisation and DZP on the R4 template."""
    add_h1(doc, "Executive summary")
    array_ref = snapshot.name or snapshot.serial_no or "the HPE Alletra Storage MP B10000 array"
    if plan.kind == DocumentKind.INITIALISATION:
        add_para(
            doc,
            f"This document records the as-built initialisation configuration of {array_ref} "
            "deployed for <Customer Name> at <Site Location>, supporting <Application/Workload> "
            "for <Purpose of using Block storage>.",
        )
        add_para(
            doc,
            "It captures the system identity, management networking, hardware inventory, "
            "service health verification, and array handover status directly from the storage system.",
        )
    else:
        add_para(
            doc,
            f"This document records the as-built SAN fabric discovery, zoning, array port, and "
            f"block storage provisioning configuration of {array_ref} deployed for <Customer Name> "
            "at <Site Location>, supporting <Application/Workload> for <Purpose of using Block storage>.",
        )
        add_para(
            doc,
            "All tables reflect the live configuration read from the storage system and attached "
            "Fibre Channel switches at document generation time.",
        )


def _start_sections_on_new_pages(doc) -> int:
    """Apply smart page breaks: keep every heading with its content; break only before the first
    body section after front matter and before heavy standalone chapters."""
    added = 0
    seen_first_body_h1 = False
    for para in doc.paragraphs:
        style = (para.style.name or "").lower() if para.style is not None else ""
        if not style.startswith("heading"):
            continue
        para.paragraph_format.keep_with_next = True
        if style != "heading 1":
            continue
        title_lc = " ".join(para.text.split()).strip().lower()
        if title_lc in _FRONT_MATTER_HEADINGS:
            continue
        explicit = any(b.get(qn("w:type")) == "page" for b in xml_of(para).iter(qn("w:br")))
        if explicit or para.paragraph_format.page_break_before:
            seen_first_body_h1 = True
            continue
        if not seen_first_body_h1:
            para.paragraph_format.page_break_before = True
            seen_first_body_h1 = True
            added += 1
        elif title_lc in _NEW_PAGE_HEADINGS:
            para.paragraph_format.page_break_before = True
            added += 1
    return added


_CUSTOM_PROPS_PART = "docProps/custom.xml"
_CUSTOM_PROPS_NS = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
_CUSTOM_VT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
_CUSTOM_FMTID = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
_CUSTOM_PROPS_CT = "application/vnd.openxmlformats-officedocument.custom-properties+xml"
_CUSTOM_PROPS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties"
_TOGGLE_CUSTOM_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<Properties xmlns="{_CUSTOM_PROPS_NS}" xmlns:vt="{_CUSTOM_VT_NS}">'
    f'<property fmtid="{_CUSTOM_FMTID}" pid="2" name="ToggleDesignation">'
    '<vt:lpwstr>  </vt:lpwstr></property></Properties>'
)


def _append_toggle_property(existing_xml: bytes) -> bytes:
    """Append ToggleDesignation with the next free pid to an existing docProps/custom.xml."""
    ET.register_namespace("", _CUSTOM_PROPS_NS)
    ET.register_namespace("vt", _CUSTOM_VT_NS)
    root = ET.fromstring(existing_xml)
    used_pids = [
        int(el.get("pid", "0"))
        for el in root
        if el.tag.endswith("}property") and (el.get("pid") or "").isdigit()
    ]
    next_pid = max(used_pids, default=1) + 1
    prop = ET.SubElement(
        root,
        f"{{{_CUSTOM_PROPS_NS}}}property",
        {"fmtid": _CUSTOM_FMTID, "pid": str(next_pid), "name": "ToggleDesignation"},
    )
    val = ET.SubElement(prop, f"{{{_CUSTOM_VT_NS}}}lpwstr")
    val.text = "  "
    return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + ET.tostring(root, encoding="utf-8")


def _ensure_toggle_designation(raw: bytes) -> bytes:
    """Ensure docProps/custom.xml defines ToggleDesignation so Word footers never show an error (O1)."""
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zin:
        names = zin.namelist()
        if _CUSTOM_PROPS_PART in names and b"ToggleDesignation" in zin.read(_CUSTOM_PROPS_PART):
            return raw
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "[Content_Types].xml" and b"/docProps/custom.xml" not in data:
                    override = f'<Override PartName="/{_CUSTOM_PROPS_PART}" ContentType="{_CUSTOM_PROPS_CT}"/>'
                    data = data.replace(b"</Types>", override.encode("utf-8") + b"</Types>")
                elif item.filename == "_rels/.rels" and b"docProps/custom.xml" not in data:
                    rel = f'<Relationship Id="rIdCustomProps" Type="{_CUSTOM_PROPS_REL}" Target="{_CUSTOM_PROPS_PART}"/>'
                    data = data.replace(b"</Relationships>", rel.encode("utf-8") + b"</Relationships>")
                elif item.filename == _CUSTOM_PROPS_PART:
                    data = _append_toggle_property(data)
                zout.writestr(item, data)
            if _CUSTOM_PROPS_PART not in names:
                zout.writestr(_CUSTOM_PROPS_PART, _TOGGLE_CUSTOM_XML.encode("utf-8"))
        return out.getvalue()


def render_document(
    plan: DocumentPlan,
    snapshot: AsBuiltSnapshot,
    *,
    template: str | Path | EllipsisType | None = ...,
) -> tuple[bytes, list[str]]:
    """Compose one per-activity as-built document from ``snapshot`` and return ``(bytes, warnings)``."""
    if template is ...:
        template = default_template()
    doc = _load_document(template)
    warnings: list[str] = []

    _set_core_properties(doc, plan, snapshot)
    r4_mode = is_r4_template(doc)
    legal_block = clear_r4_instructions(doc) if r4_mode else []

    if r4_mode:
        set_r4_header_footer(doc, plan.title)
        add_r4_cover(doc, plan.title, _cover_subtitle(plan, snapshot))
    else:
        _set_cover_title(doc, plan.title)
        chapter_set = set(plan.chapters)
        for key, heading_needle in _TEMPLATE_SECTIONS:
            if key not in chapter_set:
                remove_heading_section(doc, heading_needle)

    for key in plan.chapters:
        CHAPTERS[key].render(doc, snapshot, warnings)
        if r4_mode and key == CH_FRONT_MATTER and plan.kind != DocumentKind.REPLICATION:
            _add_r4_executive_summary(doc, plan, snapshot)

    if plan.kind == DocumentKind.REPLICATION:
        render_appendix_and_signoff(doc)

    if r4_mode:
        append_r4_legal(doc, legal_block)

    _fill_placeholders(doc, snapshot)
    renumber_table_captions(doc)
    _update_fields_on_open(doc)
    _start_sections_on_new_pages(doc)

    left = _remaining_placeholders(doc)
    if left:
        warnings.append(
            "Placeholders are still unfilled and will be visible to the customer: "
            + ", ".join(left) + ". Fill them in the workbook (or the As-built step) and regenerate, "
            "or edit the document before sending."
        )

    buf = io.BytesIO()
    doc.save(buf)
    raw = buf.getvalue()
    return raw if r4_mode else _ensure_toggle_designation(raw), warnings
