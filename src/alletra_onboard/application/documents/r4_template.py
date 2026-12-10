"""HPE Graphik R4 (.dotx) foundation helpers: cover page, headers/footers, instruction strip, legal block.

Operates strictly on the bundled ``HPE_Graphik_A4_R4.dotx`` structure without modifying styles,
themes, or master headers/footers. Non-R4 override templates pass through unchanged.
"""

from __future__ import annotations

import copy
from typing import Any

from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn

from alletra_onboard.application.documents.asbuilt_docx import xml_of

_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_SECT_PR = qn("w:sectPr")
_VAL = qn("w:val")

DISCLOSURE_CUSTOMER = "Confidential | Authorized HPE Partner and HPE Customer use only"
_COVER_NAMES = frozenset({"HPE Graphik Cover 1", "HPE Arial Cover 1"})
_LEGAL_HEADING = "External legal statement"


def _el_text(element: Any) -> str:
    return "".join(t.text or "" for t in element.iter(qn("w:t"))).strip()


def _replace_para_text(paragraph_el: Any, text: str) -> None:
    nodes = list(paragraph_el.iter(qn("w:t")))
    if not nodes:
        return
    nodes[0].text = text
    for extra in nodes[1:]:
        extra.text = ""


def _glossary_part(doc: Any) -> Any | None:
    return next(
        (p for p in doc.part.package.iter_parts() if str(p.partname) == "/word/glossary/document.xml"),
        None,
    )


def is_r4_template(doc: Any) -> bool:
    """Return True when ``doc`` is loaded from the HPE Graphik/Arial R4 template."""
    glossary = _glossary_part(doc)
    if glossary is None:
        return False
    first_texts = [_el_text(child) for child in list(doc.element.body)[:5]]
    return any(t.lower() == "important notice" for t in first_texts)


def _extract_legal_block(removed: list[Any]) -> list[Any]:
    """Copy the template's External legal statement paragraphs before clearing instruction pages."""
    paragraphs = [el for el in removed if el.tag == qn("w:p")]
    start = next(
        (i for i, p in enumerate(paragraphs) if _el_text(p).startswith(_LEGAL_HEADING)),
        None,
    )
    if start is None:
        return []
    block: list[Any] = []
    for p in paragraphs[start + 1 :]:
        text = _el_text(p)
        if not block and not text.startswith("©"):
            continue
        block.append(copy.deepcopy(p))
        if text == "HPE.com":
            break
    cleaned: list[Any] = []
    for p in block:
        text = _el_text(p)
        if text == "aXXXXXXXXENW":
            if p.find(f".//{qn('w:drawing')}") is not None:
                _replace_para_text(p, "")
                cleaned.append(p)
            continue
        if text.startswith("Trademark acknowledgments"):
            _replace_para_text(
                p,
                "All third-party marks are property of their respective owners.",
            )
        cleaned.append(p)
    return cleaned


def clear_r4_instructions(doc: Any) -> list[Any]:
    """Remove all R4 instruction pages from the body and return the preserved legal block."""
    body = doc.element.body
    removed = [child for child in list(body) if child.tag != _SECT_PR]
    legal = _extract_legal_block(removed)
    for child in removed:
        body.remove(child)
    return legal


def set_r4_header_footer(doc: Any, document_type: str, disclosure: str = DISCLOSURE_CUSTOMER) -> None:
    """Populate the R4 template's 'Document Type Name' and 'Disclosure statement' header/footer fields."""
    replacements = {
        "document type name": document_type,
        "disclosure statement": disclosure,
    }
    for section in doc.sections:
        for attr in ("first_page_header", "header", "first_page_footer", "footer"):
            part = getattr(section, attr)
            if part.is_linked_to_previous:
                continue
            if not part.paragraphs:
                continue
            container = xml_of(part.paragraphs[0]).getparent()
            if container is None:
                continue
            for p_el in container.iter(qn("w:p")):
                key = " ".join(_el_text(p_el).split()).lower()
                if key in replacements:
                    _replace_para_text(p_el, replacements[key])


def _rebind_glossary_rels(doc: Any, glossary: Any, elements: list[Any]) -> None:
    for el in elements:
        for node in el.iter():
            for attr, val in list(node.attrib.items()):
                if attr.startswith(f"{{{_R_NS}}}") and val in glossary.rels:
                    rel = glossary.rels[val]
                    target = rel.target_ref if rel.is_external else rel.target_part
                    node.set(attr, doc.part.relate_to(target, rel.reltype, is_external=rel.is_external))


def add_r4_cover(doc: Any, title: str, subtitle: str) -> None:
    """Insert the R4 template's official HPE Graphik Cover 1 building block at the start of the body."""
    glossary = _glossary_part(doc)
    if glossary is None:
        return

    root = parse_xml(glossary.blob)
    block = None
    for part in root.iter(qn("w:docPart")):
        name_el = part.find(f"{qn('w:docPartPr')}/{qn('w:name')}")
        if name_el is not None and name_el.get(_VAL) in _COVER_NAMES:
            block = part.find(qn("w:docPartBody"))
            break
    if block is None:
        return
    paragraphs = [copy.deepcopy(p) for p in block.findall(qn("w:p"))]
    _rebind_glossary_rels(doc, glossary, paragraphs)
    if len(paragraphs) > 1:
        _replace_para_text(paragraphs[1], title)
    if len(paragraphs) > 2:
        if subtitle:
            _replace_para_text(paragraphs[2], subtitle)
        else:
            paragraphs.pop(2)
    insert_items = paragraphs[:-1] if len(paragraphs) > 1 else list(paragraphs)
    has_break = any(
        b.get(qn("w:type")) == "page" for el in insert_items for b in el.iter(qn("w:br"))
    )
    if not has_break:
        page_break = OxmlElement("w:p")
        run = OxmlElement("w:r")
        brk = OxmlElement("w:br")
        brk.set(qn("w:type"), "page")
        run.append(brk)
        page_break.append(run)
        insert_items.append(page_break)
    body = doc.element.body
    for pos, el in enumerate(insert_items):
        body.insert(pos, el)


def append_r4_legal(doc: Any, legal_block: list[Any]) -> None:
    """Append the preserved R4 legal statement block cleanly at the end of the document."""
    if not legal_block:
        return
    spacer = doc.add_paragraph()
    spacer.paragraph_format.keep_with_next = True
    sect = doc.element.body.find(_SECT_PR)
    if sect is None:
        return
    for p_el in legal_block:
        sect.addprevious(copy.deepcopy(p_el))
