"""Front matter chapter: Document revision history and Proprietary notice (SPEC-032 R3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC

from alletra_onboard.application.documents.asbuilt_docx import (
    add_h1,
    add_para,
    add_table_caption,
    hpe_table,
    xml_of,
)
from alletra_onboard.application.documents.chapters.base import Chapter
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.domain.asbuilt import CH_FRONT_MATTER

PROPRIETARY_NOTICE_TEXT = (
    "This documentation is the property of, and contains confidential information of, "
    "Hewlett-Packard Enterprise Company or its affiliates. Possession and use of this "
    "documentation are authorized only as specified in Exhibit SS5 and the HPE Terms and "
    "Conditions of Sale and Services, HPE Business Terms or HPE Global Agreement or "
    "pursuant to the license accompanying this documentation."
)

REVISION_HEADERS = [
    "Change request #",
    "Document version",
    "Date",
    "Prepared / modified by",
    "Reviewed by",
    "Approved by",
    "Section and text revised",
]


@dataclass(frozen=True)
class FrontMatterView:
    project_name: str
    document_status: str
    version: str
    date: str
    revision_note: str
    proprietary_notice: str


def build_front_matter(snapshot: AsBuiltSnapshot) -> FrontMatterView:
    """Build the immutable front-matter view from the snapshot (pure, no clock access)."""
    gen = snapshot.generated_at
    if gen.tzinfo is not None:
        gen = gen.astimezone(UTC)
    project = snapshot.customer or snapshot.name or ""
    return FrontMatterView(
        project_name=project,
        document_status="Draft",
        version="V0.1",
        date=gen.strftime("%Y-%m-%d"),
        revision_note="Generated from the configuration read from the devices",
        proprietary_notice=PROPRIETARY_NOTICE_TEXT,
    )


def _find_executive_summary(doc):
    for para in doc.paragraphs:
        style = (para.style.name or "").lower() if para.style is not None else ""
        if style.startswith("heading") and "executive summary" in " ".join(para.text.split()).lower():
            return para
    return None


def render_front_matter(doc, snapshot: AsBuiltSnapshot, _warnings: list[str]) -> None:
    """Insert Document revision history and Proprietary notice before Executive Summary (R3)."""
    view = build_front_matter(snapshot)
    anchor = _find_executive_summary(doc)

    elements = [
        add_h1(doc, "Document revision history"),
        add_para(doc, f"Project name: {view.project_name}" if view.project_name else "Project name:"),
        add_para(doc, f"Document status: {view.document_status}"),
        add_table_caption(doc, "Document revision history"),
        hpe_table(
            doc,
            REVISION_HEADERS,
            [["", view.version, view.date, "", "", "", view.revision_note]],
            widths=[0.10, 0.11, 0.11, 0.14, 0.12, 0.12, 0.30],
            font_size=7,
            header_size=7,
        ),
        add_h1(doc, "Proprietary notice"),
        add_para(doc, view.proprietary_notice),
    ]

    if anchor is not None:
        anchor_el = xml_of(anchor)
        for el in elements:
            anchor_el.addprevious(xml_of(el))


FRONT_MATTER_CHAPTER = Chapter(
    key=CH_FRONT_MATTER,
    title="Front matter",
    render=render_front_matter,
)
