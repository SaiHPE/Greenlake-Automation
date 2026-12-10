"""HPE-branded Word table helper for the as-built.

Ported from the operator's own ``sapdoc.py`` deliverable builder so the as-built's tables match the
house style of the other HPE deliverables: an HPE-green header row (white bold text), grey grid
borders, subtle zebra striping, tight cell margins, and a repeating header. ``hpe_table`` builds the
table at the end of the document and returns it, so the caller can reposition it (e.g. after a heading).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Emu, Inches, Pt, RGBColor

HEADER_FILL = "01A982"   # HPE green
ZEBRA_FILL = "F2F4F5"    # subtle zebra
GRID = "B1B9BE"          # grey border
WHITE = "FFFFFF"

_TBLPR_ORDER = ["w:tblStyle", "w:tblpPr", "w:tblOverlap", "w:bidiVisual", "w:tblStyleRowBandSize",
                "w:tblStyleColBandSize", "w:tblW", "w:jc", "w:tblCellSpacing", "w:tblInd",
                "w:tblBorders", "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook"]
_TCPR_ORDER = ["w:cnfStyle", "w:tcW", "w:gridSpan", "w:hMerge", "w:vMerge", "w:tcBorders", "w:shd",
               "w:noWrap", "w:tcMar", "w:textDirection", "w:tcFitText", "w:vAlign", "w:hideMark"]


def _reorder(elem, order: list[str]) -> None:
    idx = {qn(t): i for i, t in enumerate(order)}
    for child in sorted(elem, key=lambda c: idx.get(c.tag, 999)):
        elem.append(child)


def _shade(cell, fill: str) -> None:
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def _cell_margins(cell, top=40, bottom=40, left=100, right=100) -> None:
    m = OxmlElement("w:tcMar")
    for tag, val in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        e = OxmlElement(f"w:{tag}")
        e.set(qn("w:w"), str(val))
        e.set(qn("w:type"), "dxa")
        m.append(e)
    cell._tc.get_or_add_tcPr().append(m)


def _table_borders(tbl, color=GRID, sz=4) -> None:
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{edge}")
        e.set(qn("w:val"), "single")
        e.set(qn("w:sz"), str(sz))
        e.set(qn("w:space"), "0")
        e.set(qn("w:color"), color)
        borders.append(e)
    tbl._tbl.tblPr.append(borders)


def _repeat_header(row) -> None:
    th = OxmlElement("w:tblHeader")
    th.set(qn("w:val"), "true")
    row._tr.get_or_add_trPr().append(th)


def _no_split(row) -> None:
    """Keep a row whole across a page boundary.

    The inventory and health tables regularly run past a page end; without this Word splits a row
    mid-height, leaving the top of the text on one page and the bottom on the next.
    """
    cs = OxmlElement("w:cantSplit")
    cs.set(qn("w:val"), "true")
    row._tr.get_or_add_trPr().append(cs)


def _content_width_emu(doc) -> int:
    sec = doc.sections[-1]
    return int(sec.page_width) - int(sec.left_margin) - int(sec.right_margin)


def _cell_text(cell, text, *, bold=False, color=None, size=8, align=WD_ALIGN_PARAGRAPH.LEFT) -> None:
    cell.text = ""
    para = cell.paragraphs[0]
    para.alignment = align
    para.paragraph_format.space_before = Pt(1)
    para.paragraph_format.space_after = Pt(1)
    run = para.add_run("" if text is None else str(text))
    run.bold = bold
    run.font.size = Pt(size)
    if color:
        run.font.color.rgb = RGBColor.from_string(color)


def hpe_table(doc, headers: list[str], rows, *, widths=None, font_size=8, header_size=8, zebra=True):
    """Build an HPE-styled table (green header + zebra) at the end of ``doc``; returns the table."""
    ncol = len(headers)
    tbl = doc.add_table(rows=1, cols=ncol)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.style = "Table Grid"
    tbl.autofit = False
    _table_borders(tbl)

    cw = _content_width_emu(doc)
    widths = widths or [1.0 / ncol] * ncol
    total = sum(widths) or 1
    col_emu = [int(cw * w / total) for w in widths]
    grid = tbl._tbl.find(qn("w:tblGrid"))
    if grid is not None:
        for i, gc in enumerate(grid.findall(qn("w:gridCol"))):
            if i < len(col_emu):
                gc.set(qn("w:w"), str(int(col_emu[i] / 635)))
    _reorder(tbl._tbl.tblPr, _TBLPR_ORDER)

    header_row = tbl.rows[0]
    _repeat_header(header_row)
    _no_split(header_row)
    for i, text in enumerate(headers):
        cell = header_row.cells[i]
        cell.width = Emu(col_emu[i])
        _shade(cell, HEADER_FILL)
        _cell_margins(cell)
        _cell_text(cell, text, bold=True, color=WHITE, size=header_size)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _reorder(cell._tc.get_or_add_tcPr(), _TCPR_ORDER)

    for ri, row in enumerate(rows):
        new_row = tbl.add_row()
        _no_split(new_row)
        cells = new_row.cells
        for i in range(ncol):
            cell = cells[i]
            cell.width = Emu(col_emu[i])
            _cell_margins(cell)
            if zebra and ri % 2 == 1:
                _shade(cell, ZEBRA_FILL)
            _cell_text(cell, row[i] if i < len(row) else "", size=font_size)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _reorder(cell._tc.get_or_add_tcPr(), _TCPR_ORDER)
    return tbl


def content_widths(headers: list[str], rows) -> list[float]:
    """Column-width fractions proportional to the widest cell in each column (min 4% each)."""
    n = len(headers)
    widest = [max([len(headers[i])] + [len(r[i]) for r in rows if i < len(r)]) for i in range(n)]
    total = sum(widest) or n
    return [max(0.04, w / total) for w in widest]


def add_h1(doc, title: str):
    return doc.add_paragraph(title, style="Heading 1")


def add_h2(doc, title: str):
    return doc.add_paragraph(title, style="Heading 2")


def add_h3(doc, title: str):
    return doc.add_paragraph(title, style="Heading 3")


def add_para(doc, text: str, *, bold: bool = False):
    p = doc.add_paragraph()
    p.add_run(text).bold = bold
    return p


def add_bullet(doc, text: str):
    for style in ("Bullet Level 1", "List Bullet"):
        try:
            return doc.add_paragraph(text, style=style)
        except KeyError:
            continue
    return add_para(doc, f"• {text}")


def _next_seq_num(doc, seq_name: str) -> int:
    needle = f"SEQ {seq_name}"
    count = sum(
        1 for el in doc.element.body.iter(qn("w:instrText"))
        if el.text and needle in el.text
    )
    return count + 1


def next_table_num(doc) -> int:
    """Return the next 1-based table sequence number for ``doc`` (SPEC-032 R12)."""
    return _next_seq_num(doc, "Table")


def _apply_caption_style(doc, para, style_name: str) -> None:
    try:
        para.style = doc.styles[style_name]
    except KeyError:
        pass


def _append_seq_field(para, seq_name: str, prefill: int) -> None:
    """Append a Word ``SEQ <seq_name> \\* ARABIC`` field with a pre-filled cached value (SPEC-032 R12)."""
    for kind, text in (
        ("begin", None),
        ("instr", f" SEQ {seq_name} \\* ARABIC "),
        ("separate", None),
        ("value", str(prefill)),
        ("end", None),
    ):
        run = para.add_run()
        run.bold = True
        run.font.size = Pt(8)
        if kind in ("begin", "separate", "end"):
            fc = OxmlElement("w:fldChar")
            fc.set(qn("w:fldCharType"), kind)
            run.element.append(fc)
        elif kind == "instr":
            it = OxmlElement("w:instrText")
            it.set(qn("xml:space"), "preserve")
            it.text = text
            run.element.append(it)
        else:
            t = OxmlElement("w:t")
            t.text = text
            run.element.append(t)


def populate_table_caption(p, title: str, seq_num: int) -> None:
    """Replace a paragraph's runs with a ``Table <SEQ Table>: <title>`` field (SPEC-032 R12)."""
    for run in list(p.runs):
        run.element.getparent().remove(run.element)
    p.paragraph_format.keep_with_next = True
    r_prefix = p.add_run("Table ")
    r_prefix.bold = True
    r_prefix.font.size = Pt(8)
    _append_seq_field(p, "Table", seq_num)
    r_suffix = p.add_run(f": {title}")
    r_suffix.bold = True
    r_suffix.font.size = Pt(8)


def add_table_caption(doc, title: str, seq_num: int | None = None):
    """Add a numbered Word ``SEQ Table`` caption paragraph with its pre-filled number (SPEC-032 R12)."""
    num = next_table_num(doc) if seq_num is None else seq_num
    p = doc.add_paragraph()
    _apply_caption_style(doc, p, "Caption - Table")
    populate_table_caption(p, title, num)
    return p


def add_figure(doc, image_path: Path, caption: str, *, width_inches: float = 5.6):
    """Insert an inline centered figure with a numbered Word ``SEQ Figure`` caption below it."""
    if not image_path.is_file():
        return None
    img_p = doc.add_paragraph()
    img_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    img_p.paragraph_format.keep_with_next = True
    img_p.paragraph_format.space_before = Pt(6)
    img_p.paragraph_format.space_after = Pt(2)
    img_p.add_run().add_picture(str(image_path), width=Inches(width_inches))

    cap_p = doc.add_paragraph()
    _apply_caption_style(doc, cap_p, "Caption - Figure")
    cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap_p.paragraph_format.space_after = Pt(8)
    num = _next_seq_num(doc, "Figure")
    r_prefix = cap_p.add_run("Figure ")
    r_prefix.bold = True
    r_prefix.font.size = Pt(8)
    _append_seq_field(cap_p, "Figure", num)
    r_suffix = cap_p.add_run(f": {caption}")
    r_suffix.bold = True
    r_suffix.font.size = Pt(8)
    return cap_p


def _renumber_seq(doc, seq_name: str) -> int:
    needle = f"SEQ {seq_name}"
    count = 0
    for p in doc.element.body.iter(qn("w:p")):
        runs = list(p.findall(qn("w:r")))
        in_seq = False
        after_sep = False
        for r in runs:
            instr = r.find(qn("w:instrText"))
            if instr is not None and needle in (instr.text or ""):
                in_seq = True
                continue
            fc = r.find(qn("w:fldChar"))
            if fc is not None and in_seq:
                ftype = fc.get(qn("w:fldCharType"))
                if ftype == "separate":
                    after_sep = True
                elif ftype == "end":
                    in_seq = False
                    after_sep = False
                continue
            if in_seq and after_sep:
                t = r.find(qn("w:t"))
                if t is not None:
                    count += 1
                    t.text = str(count)
                    after_sep = False
    return count


def renumber_table_captions(doc) -> int:
    """Walk all ``SEQ Table`` and ``SEQ Figure`` fields in body order and stamp sequential 1..N values."""
    _renumber_seq(doc, "Figure")
    return _renumber_seq(doc, "Table")


def xml_of(element):
    """Return the underlying lxml element of a python-docx Paragraph or Table without SLF001."""
    if hasattr(element, "runs"):
        if element.runs:
            return element.runs[0].element.getparent()
        r = element.add_run()
        p_el = r.element.getparent()
        p_el.remove(r.element)
        return p_el
    p0 = element.rows[0].cells[0].paragraphs[0]
    p_el = xml_of(p0)
    return p_el.getparent().getparent().getparent()  # w:tc -> w:tr -> w:tbl


def add_mono(doc, lines: list[str]):
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Inches(0.15)
    p.paragraph_format.space_before = Pt(3)
    p.paragraph_format.space_after = Pt(6)
    p_el = xml_of(p)
    p_pr = p_el.find(qn("w:pPr"))
    if p_pr is None:
        p_pr = OxmlElement("w:pPr")
        p_el.insert(0, p_pr)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), "F5F7F8")
    p_pr.append(shd)
    p_bdr = OxmlElement("w:pBdr")
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), "18")
    left.set(qn("w:space"), "6")
    left.set(qn("w:color"), HEADER_FILL)
    p_bdr.append(left)
    p_pr.append(p_bdr)
    for i, line in enumerate(lines):
        run = p.add_run(line or " ")
        run.font.name = "Consolas"
        run.font.size = Pt(8)
        if i < len(lines) - 1:
            run.add_break()
    return p


def add_table(doc, headers: list[str], rows: list[list[str]], widths=None):
    hpe_table(doc, headers, rows, widths=widths or content_widths(headers, rows), font_size=7, header_size=7)


def format_when(iso: str) -> str:
    """'2026-09-13T00:05:12.123+00:00' -> '2026-09-13 00:05 UTC' (anything else passes through)."""
    m = re.match(r"^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::\d{2}(?:\.\d+)?)?(Z|[+-]00:00)?", iso or "")
    if not m:
        return iso
    return f"{m.group(1)} {m.group(2)}" + (" UTC" if m.group(3) else "")


def read_failed(doc, read_errors: Mapping[str, str], command: str, warnings: list[str]) -> bool:
    """R6: a failed read is named in the section AND in the warnings; returns True when it failed."""
    err = read_errors.get(command)
    if err is None:
        return False
    add_para(doc, f"`{command}` could not be read: {err}")
    warnings.append(f"`{command}` could not be read ({err}); its section of the as-built is empty.")
    return True
