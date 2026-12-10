"""Template-backed chapters: Array configuration (Table 01 + Site/WWN), Inventory, and Health check."""

from __future__ import annotations

import copy

from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph

from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_mono,
    add_para,
    add_table_caption,
    content_widths,
    hpe_table,
    next_table_num,
    populate_table_caption,
    xml_of,
)
from alletra_onboard.application.documents.asbuilt_parse import parse_checkhealth, parse_inventory
from alletra_onboard.application.documents.chapters.base import Chapter
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.domain.asbuilt import CH_ARRAY_CONFIG, CH_HEALTH, CH_INVENTORY

# R4-native Array Configuration rows (SPEC-032 R7; Site before Name, WWN after Serial No;
# Host Ports and License deliberately excluded).
_ARRAY_CONFIG_ROWS: tuple[tuple[str, str, str], ...] = (
    ("Site", "site", ""),
    ("Name", "name", "-"),
    ("Model", "model", "-"),
    ("Serial No", "serial_no", "-"),
    ("WWN", "wwn", ""),
    ("Controller Nodes", "controller_nodes", "-"),
    ("OS Version", "os_version", "-"),
    ("Drive Cages", "drive_cages", "-"),
    ("Cache(GB)", "cache_gb", "-"),
    ("NVMe SSD Disks", "nvme_ssd_disks", "-"),
    ("Raw Capacity", "raw_capacity", "-"),
    ("RAID", "raid", "-"),
    ("InServ IP Address", "mgmt_ip", "-"),
    ("InServ Netmask Address", "netmask", "-"),
    ("InServ Gateway Address", "gateway", "-"),
    ("NTP", "ntp", "-"),
    ("DNS Servers", "dns", "-"),
)

# Template Table-01 label (column 0, as it appears in the doc) -> AsBuiltSnapshot field.
_LABEL_TO_FIELD: dict[str, str] = {
    "name": "name",
    "model": "model",
    "serial no": "serial_no",
    "controller nodes": "controller_nodes",
    "os version": "os_version",
    "drive cages": "drive_cages",
    "cache(gb)": "cache_gb",
    "nvme ssd disks (15.36 tb)": "nvme_ssd_disks",
    "nvme ssd disks": "nvme_ssd_disks",
    "raw capacity": "raw_capacity",
    "raid": "raid",
    "host ports": "host_ports",
    "inserv ip address": "mgmt_ip",
    "inserv netmask address": "netmask",
    "inserv gateway address": "gateway",
    "ntp": "ntp",
    "dns servers": "dns",
}


def norm_label(text: str) -> str:
    return " ".join(str(text).split()).strip().rstrip(":").strip()


_W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
_CLONE_DROP_ATTRS = (f"{{{_W14_NS}}}paraId", f"{{{_W14_NS}}}textId")


def _set_cell_text(cell, text: str, *, blank_fallback: str = "-") -> None:
    first = cell.paragraphs[0]
    value = text if text else blank_fallback
    if first.runs:
        first.runs[0].text = value
        for run in list(first.runs[1:]):
            run.element.getparent().remove(run.element)
    else:
        first.add_run(value)
    for extra in cell.paragraphs[1:]:
        p_el = xml_of(extra)
        p_el.getparent().remove(p_el)


def _find_config_table(doc):
    for table in doc.tables:
        if any(norm_label(r.cells[0].text).lower() in _LABEL_TO_FIELD for r in table.rows if r.cells):
            return table
    return None


def _clone_tr(row):
    src_p = xml_of(row.cells[0].paragraphs[0])
    src_tr = src_p.getparent().getparent()  # w:p -> w:tc -> w:tr
    cloned = copy.deepcopy(src_tr)
    for el in cloned.iter():
        for attr in _CLONE_DROP_ATTRS:
            el.attrib.pop(attr, None)
    return src_tr, cloned


def _find_row_index(table, label: str) -> int | None:
    target = label.lower()
    for idx, row in enumerate(table.rows):
        if row.cells and norm_label(row.cells[0].text).lower() == target and len(row.cells) > 1:
            return idx
    return None


def _insert_styled_row(table, *, before: str | None = None, after: str | None = None):
    """Clone an anchor row's XML and insert before/after it so borders, green fill and fonts match."""
    anchor_label = before or after
    anchor_idx = _find_row_index(table, anchor_label) if anchor_label else None
    if anchor_idx is not None:
        src_tr, cloned = _clone_tr(table.rows[anchor_idx])
        if before is not None:
            src_tr.addprevious(cloned)
            return table.rows[anchor_idx]
        src_tr.addnext(cloned)
        return table.rows[anchor_idx + 1]
    if len(table.rows) >= 2 and len(table.rows[-1].cells) >= 2:
        _src_tr, cloned = _clone_tr(table.rows[-1])
        xml_of(table).append(cloned)
        return table.rows[-1]
    return table.add_row()


def _ensure_extra_row(
    table, label: str, value: str, *, before: str | None = None, after: str | None = None,
) -> None:
    """Update or insert a Site/WWN row in Table 01 (SPEC-032 R7; blank if empty, never 'None')."""
    existing = _find_row_index(table, label)
    if existing is not None:
        _set_cell_text(table.rows[existing].cells[1], value, blank_fallback="")
        return
    if len(table.columns) >= 2:
        new_row = _insert_styled_row(table, before=before, after=after)
        _set_cell_text(new_row.cells[0], label, blank_fallback="")
        _set_cell_text(new_row.cells[1], value, blank_fallback="")


def _convert_table01_caption(doc) -> None:
    """Convert the template's typed 'Table 01 :...' caption into a real SEQ Table field (M4)."""
    needle = "alletra storage hardware and configuration"
    for para in doc.paragraphs:
        if needle in para.text.lower() and "table" in para.text.lower():
            populate_table_caption(
                para, "Alletra Storage hardware and configuration", next_table_num(doc),
            )
            return


def render_array_config(doc, snapshot: AsBuiltSnapshot, _warnings: list[str]) -> None:
    """Fill Table 01 in a legacy template, or render the R4-native Alletra configuration chapter (R7)."""
    _convert_table01_caption(doc)
    table = _find_config_table(doc)
    if table is None:
        add_h1(doc, "Alletra configuration")
        add_para(
            doc,
            "The table below records the HPE Alletra Storage MP B10000 hardware, firmware, and "
            "management network configuration read from the array.",
        )
        add_table_caption(doc, "Alletra Storage hardware and configuration")
        rows = [
            [label, getattr(snapshot, field) or fallback]
            for label, field, fallback in _ARRAY_CONFIG_ROWS
        ]
        hpe_table(doc, ["Parameter", "Value"], rows, widths=[0.35, 0.65], font_size=8, header_size=8)
        return
    values = {label: getattr(snapshot, field) for label, field in _LABEL_TO_FIELD.items()}
    for row in table.rows:
        if not row.cells:
            continue
        key = norm_label(row.cells[0].text).lower()
        if key in values and len(row.cells) > 1:
            _set_cell_text(row.cells[1], values[key])
            if key.startswith("nvme ssd disks ("):
                _set_cell_text(row.cells[0], "NVMe SSD Disks")
    _ensure_extra_row(table, "Site", snapshot.site or "", before="Name")
    _ensure_extra_row(table, "WWN", snapshot.wwn or "", after="Serial No")


def find_template_heading(doc, needle: str) -> Paragraph | None:
    for para in doc.paragraphs:
        if not (para.style and para.style.name and para.style.name.lower().startswith("heading")):
            continue
        if needle in norm_label(para.text).lower():
            return para
    return None


def _drop_blank_paragraphs_after(heading) -> None:
    node = xml_of(heading).getnext()
    while node is not None and node.tag == qn("w:p"):
        following = node.getnext()
        if "".join(node.itertext()).strip():
            break
        node.getparent().remove(node)
        node = following


def _place_after(anchor_el, element):
    xml = xml_of(element)
    anchor_el.addnext(xml)
    return xml


def _insert_mono_after(heading, text: str, doc):
    para = doc.add_paragraph()
    lines = (text or "").splitlines() or ["(no output captured)"]
    for i, line in enumerate(lines):
        run = para.add_run(line or " ")
        run.font.name = "Consolas"
        run.font.size = Pt(7)
        if i < len(lines) - 1:
            run.add_break()
    return _place_after(xml_of(heading), para)


def _bold_para_after(anchor_el, caption: str, doc):
    para = doc.add_paragraph()
    para.add_run(caption).bold = True
    return _place_after(anchor_el, para)


def _render_inventory_sections(doc, snapshot: AsBuiltSnapshot) -> None:
    sections = parse_inventory(snapshot.inventory)
    if not sections:
        lines = (snapshot.inventory or "").splitlines() or ["(no output captured)"]
        add_mono(doc, lines)
        return
    for title, headers, rows in sections:
        if title:
            add_table_caption(doc, title)
        hpe_table(doc, headers, rows, widths=content_widths(headers, rows), font_size=7, header_size=7)


def render_inventory(doc, snapshot: AsBuiltSnapshot, _warnings: list[str]) -> None:
    heading = find_template_heading(doc, "inventory")
    if heading is None:
        add_h1(doc, "HPE GreenLake for Block hardware Inventory")
        add_para(
            doc,
            "Hardware component inventory captured from the array (showinventory -csvtable).",
        )
        _render_inventory_sections(doc, snapshot)
        return
    _drop_blank_paragraphs_after(heading)
    sections = parse_inventory(snapshot.inventory)
    if not sections:
        _insert_mono_after(heading, snapshot.inventory, doc)
        return
    anchor = xml_of(heading)
    for title, headers, rows in sections:
        if title:
            anchor = _bold_para_after(anchor, title, doc)
        tbl = hpe_table(doc, headers, rows, widths=content_widths(headers, rows), font_size=7, header_size=7)
        anchor = _place_after(anchor, tbl)


def _render_health_tables(doc, snapshot: AsBuiltSnapshot) -> None:
    summary, detail = parse_checkhealth(snapshot.checkhealth)
    if not summary and not detail:
        lines = (snapshot.checkhealth or "").splitlines() or ["(no output captured)"]
        add_mono(doc, lines)
        return
    if summary:
        add_table_caption(doc, "Checkhealth summary")
        hpe_table(
            doc, ["Component", "Summary Description", "Qty"], summary,
            widths=[0.20, 0.66, 0.14], font_size=8, header_size=8,
        )
    if detail:
        add_table_caption(doc, "Checkhealth details")
        hpe_table(
            doc, ["Component", "Identifier", "Detailed Description", "Resolution"], detail,
            widths=[0.12, 0.28, 0.48, 0.12], font_size=8, header_size=8,
        )


def render_health(doc, snapshot: AsBuiltSnapshot, _warnings: list[str]) -> None:
    heading = find_template_heading(doc, "checkhealth")
    if heading is None:
        add_h1(doc, "HPE GreenLake for Block checkhealth report")
        add_para(
            doc,
            "Service health check output captured from the array (checkhealth -svc -detail).",
        )
        _render_health_tables(doc, snapshot)
        return
    _drop_blank_paragraphs_after(heading)
    summary, detail = parse_checkhealth(snapshot.checkhealth)
    if not summary and not detail:
        _insert_mono_after(heading, snapshot.checkhealth, doc)
        return
    anchor = xml_of(heading)
    if summary:
        anchor = _bold_para_after(anchor, "Summary", doc)
        tbl = hpe_table(
            doc, ["Component", "Summary Description", "Qty"], summary,
            widths=[0.20, 0.66, 0.14], font_size=8, header_size=8,
        )
        anchor = _place_after(anchor, tbl)
    if detail:
        anchor = _bold_para_after(anchor, "Details", doc)
        tbl = hpe_table(
            doc, ["Component", "Identifier", "Detailed Description", "Resolution"], detail,
            widths=[0.12, 0.28, 0.48, 0.12], font_size=8, header_size=8,
        )
        anchor = _place_after(anchor, tbl)


def remove_heading_section(doc, needle: str) -> None:
    """Remove a template H1 section (heading through next H1) when its chapter is excluded."""
    heading = find_template_heading(doc, needle)
    if heading is None:
        return
    h_el = xml_of(heading)
    node = h_el.getnext()
    h_el.getparent().remove(h_el)
    while node is not None:
        following = node.getnext()
        if node.tag == qn("w:p"):
            ppr = node.find(qn("w:pPr"))
            pstyle = ppr.find(qn("w:pStyle")) if ppr is not None else None
            val = (pstyle.get(qn("w:val")) or "").lower() if pstyle is not None else ""
            if val in ("heading1", "heading 1"):
                break
        if node.tag == qn("w:sectPr"):
            break
        node.getparent().remove(node)
        node = following


ARRAY_CONFIG_CHAPTER = Chapter(
    key=CH_ARRAY_CONFIG,
    title="Array configuration",
    render=render_array_config,
)
INVENTORY_CHAPTER = Chapter(
    key=CH_INVENTORY,
    title="Hardware inventory",
    render=render_inventory,
)
HEALTH_CHAPTER = Chapter(
    key=CH_HEALTH,
    title="Health check",
    render=render_health,
)
