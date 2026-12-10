import io

import docx
from docx.oxml.ns import qn

from alletra_onboard.application.documents.compose import (
    _text_parts,
    default_template,
    render_document,
)
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.domain.asbuilt import documents_for
from alletra_onboard.domain.workflow import RunMode


def _render_init(snapshot: AsBuiltSnapshot):
    plan = documents_for(RunMode.FULL_ONBOARDING, [])[0]
    raw, warnings = render_document(plan, snapshot)
    doc = docx.Document(io.BytesIO(raw))
    text = "".join(t.text or "" for t in doc.element.body.iter(qn("w:t")))
    return doc, text, warnings

_CHECKHEALTH = (
    "Checking alert\n"
    "Component ----Summary Description---- Qty\n"
    "Alert     New alerts                    9\n"
    "Cage      Cages degraded                1\n"
    "----------------------------------------\n"
    "        2 total                        10\n"
    "\n"
    "Component --Identifier-- ---Detailed Description--- Resolution\n"
    "Alert     hw_cage:1      Cage over temperature      Manual\n"
    "-------------------------------------------------------------\n"
    "       1 total                                      10\n"
)

_INVENTORY = (  # showinventory -csvtable output
    "-----------------------Cage Inventory--------------------,,,\n"
    "Cage,-Name-,-Manufacturer-,-Type-\n"
    "1,cage1,HPE,DCN7\n"
    ",,,\n"
    "-----------------------Disk Inventory--------------------,,,\n"
    "Id,CagePos,State,--MFR--\n"
    "0,1:1,normal,SAMSUNG\n"
)

_SAMPLE = AsBuiltSnapshot(
    customer="ACME Corp", site="Bengaluru DC1",
    application_workload="VMware vSphere cluster",
    purpose="primary datastore for the vault zone",
    name="MPB10K-E24U21-LZ", model="HPE Alletra Storage MP",
    serial_no="SGHD45FF0Y", controller_nodes="2", os_version="10.5.51", drive_cages="1 (cage1)",
    cache_gb="503 GiB", nvme_ssd_disks="10 x 3.84 TB NVMe SSD", raw_capacity="34.9 TiB",
    raid="RAID 6 (SSD_r6)", host_ports="8 x 32Gbps FC target",
    mgmt_ip="10.64.154.225", netmask="255.255.248.0", gateway="10.64.159.254",
    ntp="ntp.example.net", dns="10.203.96.10, 10.203.96.9",
    inventory=_INVENTORY, checkhealth=_CHECKHEALTH,
)


def test_default_template_is_the_bundled_r4_dotx():
    t = default_template()
    assert t is not None and t.name == "asbuilt_template.dotx" and t.is_file()


def test_generate_fills_cover_table01_and_renders_checkhealth_tables():
    doc, text, warnings = _render_init(_SAMPLE)

    # cover-page customer name replaced
    assert "ACME Corp" in text and "<Customer Name>" not in text
    assert warnings == [], warnings          # a fully-supplied deployment warns about nothing

    # Array configuration table (doc.tables[0] is Document revision history)
    t01 = {r.cells[0].text.strip(): r.cells[1].text.strip() for r in doc.tables[1].rows}
    assert t01["Serial No"] == "SGHD45FF0Y"
    assert t01["InServ IP Address"] == "10.64.154.225"
    assert t01["Cache(GB)"].startswith("503 GiB")
    assert t01["NVMe SSD Disks"] == "10 x 3.84 TB NVMe SSD"
    assert not any("15.36" in label for label in t01)

    # checkhealth + inventory rendered as HPE Word tables (found by their headers, any order)
    all_headers = [tuple(c.text.strip() for c in t.rows[0].cells) for t in doc.tables]
    assert ("Component", "Summary Description", "Qty") in all_headers
    assert any(h[:2] == ("Component", "Identifier") for h in all_headers)
    assert any("Manufacturer" in h for h in all_headers)  # an inventory sub-table

    # inventory values landed in a table, and R4 legal footer + Executive summary are present
    assert "cage1" in text and "SAMSUNG" in text
    assert "Executive summary" in text
    assert "Hewlett Packard Enterprise Development LP" in text
    # R4 instruction pages must never survive into a rendered document
    assert "Template usage" not in text and "Important notice" not in text


def test_generate_leaves_placeholder_when_no_customer():
    _doc, text, warnings = _render_init(AsBuiltSnapshot(serial_no="SGH123"))
    assert "<Customer Name>" in text  # untouched when the operator gives no customer
    assert any("Placeholders are still unfilled" in w for w in warnings)
    assert any("<Customer Name>" in w for w in warnings)


def test_every_narrative_placeholder_is_filled():
    """The 2026-08-17 template puts four operator-supplied values in prose, and spells the customer
    THREE ways — <Customer name> in Executive Summary, <Customer Name> in Introduction and
    Environment Overview. An exact-match replace shipped a literal placeholder in the opening
    paragraph of the document handed to the customer."""
    _doc, text, warnings = _render_init(_SAMPLE)

    for value in ("ACME Corp", "Bengaluru DC1", "VMware vSphere cluster",
                  "primary datastore for the vault zone"):
        assert value in text, value
    assert "<" not in text.replace("<=", ""), "a placeholder survived into the finished document"
    assert warnings == []


def _all_text(doc):
    """Body + headers/footers — what the reader actually sees on every page."""
    return "".join(t.text or "" for part in _text_parts(doc) for t in part.iter(qn("w:t")))


def test_host_ports_row_is_not_in_the_document():
    """"Host Ports" was REMOVED from the array configuration table (2026-08-18, operator decision)."""
    doc, text, _warnings = _render_init(_SAMPLE)
    t01_labels = [" ".join(r.cells[0].text.split()).strip().lower() for r in doc.tables[1].rows]
    assert "host ports" not in t01_labels
    assert "Host Ports" not in text
    assert "8 x 32Gbps FC target" not in text


def test_r4_header_and_footer_carry_title_and_disclosure():
    """HPE Graphik R4 sets Document Type Name and Disclosure statement in headers/footers with no
    leftover template placeholders."""
    doc, _text, warnings = _render_init(_SAMPLE)

    first_header = "".join(
        t.text or "" for s in doc.sections for t in s.first_page_header._element.iter(qn("w:t"))
    )
    footer = "".join(
        t.text or "" for s in doc.sections for t in s.footer._element.iter(qn("w:t"))
    )
    assert "Array Initialisation As-Built" in first_header
    assert "Document Type Name" not in first_header
    assert "Confidential | Authorized HPE Partner and HPE Customer use only" in first_header
    assert "Confidential | Authorized HPE Partner and HPE Customer use only" in footer
    assert "Disclosure statement" not in footer
    assert warnings == []


def test_spelling_variants_of_one_field_all_fill():
    """Four spellings of the same field across cover, body, header and footer."""
    from alletra_onboard.application.documents.compose import _FIELD_BY_KEY, _placeholder_key

    for spelling in ("<Customer Name>", "<Customer name>", "<CustomerName>", "<customer  name>"):
        assert _FIELD_BY_KEY.get(_placeholder_key(spelling)) == "customer", spelling


def test_remaining_placeholders_sees_headers_and_split_runs(tmp_path):
    """An unfilled placeholder in a header must be WARNED about, not silently shipped."""
    tpl = tmp_path / "hdr_placeholder.docx"
    stub = docx.Document()
    stub.sections[0].header.paragraphs[0].text = "<Customer Name> Header"
    stub.save(str(tpl))

    raw, warnings = render_document(documents_for(RunMode.FULL_ONBOARDING, [])[0], AsBuiltSnapshot(serial_no="SGH123"), template=tpl)
    doc = docx.Document(io.BytesIO(raw))
    header = "".join(t.text or "" for s in doc.sections for t in s.header._element.iter(qn("w:t")))

    assert "<" in header
    assert any("Placeholders are still unfilled" in w for w in warnings)


def test_smart_page_breaks_keep_headings_with_content_and_break_only_at_major_chapters():
    """Smart page breaks: Front matter shares page 2 (Proprietary notice flows under Revision
    history); the first body H1 and heavy standalone chapters start on fresh pages; every heading
    keeps with next so nothing is orphaned."""
    doc, _text, _warnings = _render_init(_SAMPLE)

    h1 = {p.text.strip(): p for p in doc.paragraphs if (p.style.name or "").lower() == "heading 1"}
    assert len(h1) >= 5
    for title, para in h1.items():
        assert para.paragraph_format.keep_with_next, f"heading can be stranded: {title!r}"
    # Proprietary notice flows on page 2 with Document revision history (no wasted blank page)
    assert not h1["Proprietary notice"].paragraph_format.page_break_before
    # First body section (Executive summary) breaks cleanly onto page 3; Alletra configuration flows right beneath it
    assert h1["Executive summary"].paragraph_format.page_break_before
    assert not h1["Alletra configuration"].paragraph_format.page_break_before
    assert h1["HPE GreenLake for Block hardware Inventory"].paragraph_format.page_break_before
    assert h1["HPE GreenLake for Block checkhealth report"].paragraph_format.page_break_before


def test_generated_table_rows_do_not_split_across_pages():
    """A long inventory/health table must break BETWEEN rows, not through one."""
    doc, _text, _warnings = _render_init(_SAMPLE)

    generated = [t for t in doc.tables if "Component" in t.rows[0].cells[0].text or
                 "Cage" in t.rows[0].cells[0].text or "Id" in t.rows[0].cells[0].text]
    assert generated, "no generated tables found"
    for table in generated:
        for row in table.rows:
            trPr = row._tr.find(qn("w:trPr"))
            assert trPr is not None and trPr.find(qn("w:cantSplit")) is not None
        header_trPr = table.rows[0]._tr.find(qn("w:trPr"))
        assert header_trPr.find(qn("w:tblHeader")) is not None   # repeats on every page


def test_inventory_section_is_found_despite_the_heading_rename():
    """REGRESSION: the heading was matched with `== "alletra inventory"`. HPE renamed it to
    "HPE GreenLake for Block hardware Inventory", so the anchor missed and the ENTIRE hardware
    inventory was dropped from the document — with no error, no warning, and a saved .docx."""
    doc, text, warnings = _render_init(_SAMPLE)

    assert "HPE GreenLake for Block hardware Inventory" in text     # the new heading is present...
    assert "cage1" in text and "SAMSUNG" in text                     # ...and so is its content
    assert any("Manufacturer" in tuple(c.text.strip() for c in t.rows[0].cells) for t in doc.tables)
    assert not any("Inventory" in w for w in warnings)


def test_a_bare_template_still_renders_inventory_and_checkhealth_cleanly(tmp_path):
    """On a blank template without pre-existing headings, R4-native renderers append the sections cleanly."""
    import docx as _docx

    bare = tmp_path / "bare_template.docx"
    stub = _docx.Document()
    stub.add_paragraph("Nothing useful here")
    stub.save(str(bare))

    raw, warnings = render_document(documents_for(RunMode.FULL_ONBOARDING, [])[0], _SAMPLE, template=bare)
    doc = _docx.Document(io.BytesIO(raw))
    text = "".join(t.text or "" for t in doc.element.body.iter(qn("w:t")))

    assert raw
    assert "HPE GreenLake for Block hardware Inventory" in text and "cage1" in text
    assert "HPE GreenLake for Block checkhealth report" in text and "hw_cage:1" in text
    assert not warnings
