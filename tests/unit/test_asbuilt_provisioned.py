"""SPEC-002 — the as-built documents the provisioned array. Each test cites the requirement it proves.

Parsers are pinned to `tests/fixtures/rack13_array/` (rack13arcus, 2026-09-13 00:07, after run 2)."""

from __future__ import annotations

import io
from pathlib import Path

import docx
from docx.oxml.ns import qn

from alletra_onboard.application.documents import asbuilt_parse as ap
from alletra_onboard.application.documents.compose import render_document
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.domain.array_parse import parse_cli_sets
from alletra_onboard.domain.asbuilt import documents_for
from alletra_onboard.domain.provisioning import VlunTemplate
from alletra_onboard.domain.workflow import RunMode

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "rack13_array"


def _fx(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def _render(snap: AsBuiltSnapshot, mode: RunMode = RunMode.CUSTOM, steps: list[str] | None = None) -> tuple[bytes, list[str]]:
    return render_document(documents_for(mode, ["provision"] if steps is None else steps)[-1], snap)


def _read(src):
    doc = docx.Document(io.BytesIO(src)) if isinstance(src, bytes) else docx.Document(str(src))
    text = "".join(t.text or "" for t in doc.element.body.iter(qn("w:t")))
    return doc, text


def _headings(doc) -> list[tuple[str, str]]:
    return [(p.style.name, p.text.strip()) for p in doc.paragraphs
            if p.style is not None and p.style.name.lower().startswith("heading")]


def _tables_by_header(doc) -> dict[tuple[str, ...], list[list[str]]]:
    out = {}
    for t in doc.tables:
        rows = [[c.text.strip() for c in r.cells] for r in t.rows]
        out.setdefault(tuple(rows[0]), []).extend(rows[1:])
    return out


def _array_data(**over) -> AsBuiltSnapshot:
    data = AsBuiltSnapshot(
        customer="ACME", serial_no="CZ2D2K014S", name="rack13arcus",
        showhost_d=_fx("showhost_d.txt"), showhostset=_fx("showhostset.txt"),
        showvv=_fx("showvv.txt"), showvvset=_fx("showvvset.txt"),
        showvlun_t=_fx("showvlun_t.txt"), showvlun_a=_fx("showvlun_a.txt"),
    )
    return data.model_copy(update=over) if over else data


# ------------------------------------------------------------------ R2, R7, R10 — showvv

def test_parse_showvv_pins_the_capture():
    rows = ap.parse_showvv(_fx("showvv.txt"))
    assert len(rows) == 51                                       # "51 total"
    by = {r["Name"]: r for r in rows}
    v = by["zz_t2_vol02"]
    assert v["Prov"] == "tdvv" and v["Dedup"] == "Yes" and v["VSize(MiB)"] == "1024" and v["Type"] == "base"
    snap = by["vol1.0.260910000000"]
    assert snap["Type"] == "vcopy" and snap["CopyOf"] == "vol1.0" and snap["Prov"] == "snp"
    assert by[".mgmtdata"]["Prov"] == "full"
    assert by["zz_t2_vol03"]["VSize(MiB)"] == "2048"


def test_parse_showvv_showcols_is_header_driven():
    text = (
        "Id Name        Prov Type CPG    VSize_MB\n"
        "92 zz_t2_vol01 tpvv base SSD_r6     1024\n"
        "95 odd_one     tpvv base NL_r6      2048\n"
        "--------------------------------------------------\n"
        " 2 total                              3072\n"
    )
    rows = ap.parse_showvv(text)
    assert [r["Name"] for r in rows] == ["zz_t2_vol01", "odd_one"]
    assert rows[0]["CPG"] == "SSD_r6" and rows[1]["CPG"] == "NL_r6" and rows[0]["VSize_MB"] == "1024"
    assert ap.parse_showvv("") == []
    # the column list this OS actually offers (showvv -listcols, rack13arcus 2026-09-13): CPG, not UsrCPG
    listcols = _fx("showvv_listcols.txt")
    assert ",CPG," in listcols and "UsrCPG" not in listcols.split("Invalid columns")[0]
    assert "Invalid columns specified: UsrCPG SnpCPG" in listcols
    # and the corrected command, run live on 2026-09-13 (S-2 setup): header-driven parse gets the CPG
    live = ap.parse_showvv(_fx("showvv_showcols_cpg.txt"))
    assert live == [{"Id": "101", "Name": "zz_t3_vol01", "Prov": "tpvv", "Type": "base", "CPG": "SSD_r6", "VSize_MB": "10240"}]


# ------------------------------------------------------------------ R1, R2, R10 — sets

def test_parse_cli_sets_pins_hostset_and_vvset_captures():
    hs = parse_cli_sets(_fx("showhostset.txt"))
    assert len(hs) == 6
    assert hs["zz_t2_hs"] == ["10.132.30.136"]
    assert hs["grp3_alletra"] == ["grp3_vmenode1", "grp3_vmenode2", "grp3_vmenode3"]

    vs = parse_cli_sets(_fx("showvvset.txt"))
    assert len(vs) == 9
    assert vs["vol1"] == ["vol1.0", "vol1.1", "vol1.2"]
    assert len(vs["vol11788928808342783376"]) == 12
    assert vs["test.Snapset"] == []                              # `--` = empty
    assert vs["VortexTestinstanc-3IUw"] == ["root-KVx6"]
    assert parse_cli_sets(_fx("showvvset_none.txt")) == {}
    assert parse_cli_sets("") == {}


# ------------------------------------------------------------------ R3, R10 — templates

def test_parse_showvlun_templates_cli_pins_the_capture():
    t = ap.parse_showvlun_templates_cli(_fx("showvlun_t.txt"))
    assert t == [
        VlunTemplate(volume="zz_t2_vol03", target="10.132.30.136", lun=2),
        VlunTemplate(volume="zz_t2_vol01", target="set:zz_t2_hs", lun=0),
        VlunTemplate(volume="zz_t2_vol02", target="set:zz_t2_hs", lun=1),
    ]


# ------------------------------------------------------------------ R1 — hosts section

def test_hosts_section_lists_hosts_sets_and_unclaimed_logins(tmp_path):
    out, warnings = _render(_array_data())
    doc, _text = _read(out)
    tables = _tables_by_header(doc)
    hosts = tables[("Host ID", "Host name", "Serial number", "Rack", "U location")]
    assert any(r[1] == "10.132.30.136" for r in hosts)
    assert not any(r[1] in ("--", "") for r in hosts)          # unclaimed logins are not "hosts"

    details = tables[("ID", "Host name", "Persona", "HBA WWPN")]
    host_rows = [r for r in details if r[1] == "10.132.30.136"]
    assert host_rows and host_rows[0][2] == "VMware"
    wwpns = {r[3].replace(":", "").upper() for r in host_rows}
    assert "10005CED8C5312A8" in wwpns and "10005CED8C5312A9" in wwpns

    sets = tables[("ID", "Host set name", "Host members")]
    assert any(r[1] == "zz_t2_hs" and r[2] == "10.132.30.136" for r in sets) and len(sets) == 6
    assert not [w for w in warnings if "showhost" in w or "showhostset" in w]


# ------------------------------------------------------------------ R2 — volumes section

def test_volumes_section_hides_system_and_snapshot_volumes_but_counts_them(tmp_path):
    cpg = (
        "Id Name        Prov Type CPG    VSize_MB\n"
        "92 zz_t2_vol01 tpvv base SSD_r6     1024\n"
        "93 zz_t2_vol02 tdvv base SSD_r6     1024\n"
    )
    out, _ = _render(_array_data(showvv_cpg=cpg))
    doc, text = _read(out)
    tables = _tables_by_header(doc)
    vols = tables[("Volume", "Provisioning", "Dedup", "Compression", "Size (GiB)", "CPG", "Snapshots", "VV set")]
    names = [r[0] for r in vols]
    assert "zz_t2_vol02" in names and "vol1.0" in names
    assert ".mgmtdata" not in names and "admin" not in names       # system volumes counted, not listed
    assert "vol1.0.260910000000" not in names                       # snapshots counted, not listed
    v2 = next(r for r in vols if r[0] == "zz_t2_vol02")
    assert v2[1] == "tdvv" and v2[2] == "Yes" and v2[4] == "1" and v2[5] == "SSD_r6"
    v3 = next(r for r in vols if r[0] == "zz_t2_vol03")
    assert v3[5] == "—"                                             # no CPG read for this one
    vol10 = next(r for r in vols if r[0] == "vol1.0")
    assert vol10[6] == "4" and vol10[7] == "vol1"                   # 4 snapshots, in VV set vol1
    assert "snapshot" in text and "system volume" in text          # the one-line count


# ------------------------------------------------------------------ R3 — presentations section

def test_presentations_section_joins_templates_with_active_paths(tmp_path):
    out, _ = _render(_array_data())
    doc, _text = _read(out)
    pres = _tables_by_header(doc)[("LUN", "Volume", "Presented to", "Active paths")]
    assert len(pres) == 3
    by = {r[1]: r for r in pres}
    assert by["zz_t2_vol01"][0] == "0" and by["zz_t2_vol01"][2] == "host set zz_t2_hs"
    assert by["zz_t2_vol03"][2] == "host 10.132.30.136"
    assert by["zz_t2_vol01"][3].startswith("4 ") and "10.132.30.136" in by["zz_t2_vol01"][3]


def test_a_presentation_nobody_can_see_says_so(tmp_path):
    out, _ = _render(_array_data(showvlun_a="Lun VVName HostName -Host_WWN- Port Type Status ID\n0 total\n"))
    doc, _ = _read(out)
    pres = _tables_by_header(doc)[("LUN", "Volume", "Presented to", "Active paths")]
    assert all("none" in r[3] for r in pres)


# ------------------------------------------------------------------ customer doc has no tool change record

def test_customer_document_omits_change_record_and_tool_logs(tmp_path):
    result = {"outcomes": [
        {"kind": "host", "name": "10.132.30.136", "status": "updated", "detail": "adds 1 WWN"},
    ], "error": None, "removals": [{"kind": "host", "name": "10.132.30.136", "command": "removehost 10.132.30.136"}]}
    out, _ = _render(
        _array_data(provisioning_result=result, provisioning_applied_at="2026-09-13T00:05:12+00:00"),
    )
    doc, text = _read(out)
    h1 = [t for s, t in _headings(doc) if s == "Heading 1"]
    assert "Storage provisioning" in h1
    assert "Change record" not in h1
    assert "To remove what this run created" not in text
    assert "Commands run on the array" not in text
    assert "Device fingerprints" not in text


# ------------------------------------------------------------------ R6 — empty vs failed

def test_a_failed_read_is_named_in_the_section_and_in_the_warnings(tmp_path):
    data = _array_data(showhostset="", read_errors={"showhostset": "command timed out after 60s"})
    out, warnings = _render(data)
    _, text = _read(out)
    assert "showhostset" in text and "command timed out" in text
    assert any("showhostset" in w and "timed out" in w for w in warnings)
    assert "The array reports no host sets." not in text


def test_an_empty_array_section_says_so_without_a_warning(tmp_path):
    data = _array_data(showhostset="No host set listed\n", showvvset="No vv set listed\n",
                       showvlun_t="Lun VVName HostName -Host_WWN- Port Type\n0 total\n")
    out, warnings = _render(data)
    _, text = _read(out)
    assert "No host sets on the array." in text
    assert "The array reports no presentations." in text
    assert not [w for w in warnings if "showhostset" in w or "showvvset" in w or "showvlun" in w]


# ------------------------------------------------------------------ R9 — headings + TOC

def test_provisioning_heading_and_toc_update_on_open(tmp_path):
    out, _ = _render(_array_data())
    doc, _ = _read(out)
    h1 = [t for s, t in _headings(doc) if s == "Heading 1"]
    assert "Storage provisioning" in h1
    assert "Change record" not in h1
    assert doc.settings.element.find(qn("w:updateFields")) is not None


# ------------------------------------------------------------------ R6, R4, R5 — the step

class _Cli:
    def __init__(self, fail: str | None = None, outputs: dict[str, str] | None = None):
        self.fail, self.ran, self.outputs = fail, [], outputs or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, cmd, timeout=None):
        self.ran.append(cmd)
        if self.fail and cmd.startswith(self.fail):
            from alletra_onboard.domain.errors import ArrayCliError

            raise ArrayCliError(f"{cmd} failed on purpose")
        return self.outputs.get(cmd, f"# {cmd}\n")


def test_collect_continues_past_a_failing_command(monkeypatch):
    from alletra_onboard.application.documents import collect
    from alletra_onboard.domain.shared import EndpointCreds

    cli = _Cli(fail="showvvset")
    monkeypatch.setattr(collect, "make_array_cli", lambda creds: cli)
    fields = collect.collect_array(EndpointCreds(host="10.0.0.1", username="u", password="p"), collect.CollectorClients())
    data = AsBuiltSnapshot.model_validate(fields)
    assert "showvvset" in data.read_errors and "failed on purpose" in data.read_errors["showvvset"]
    assert data.showvlun_t.startswith("# showvlun -t")          # the reads after the failure still ran
    assert data.showvv_cpg.startswith("# showvv -showcols") and ",CPG," in data.showvv_cpg
    assert "UsrCPG" not in data.showvv_cpg                       # rejected by OS 10.5.55 (C-1)
    assert "showhost -d" in cli.ran and "showhostset" in cli.ran and "showvlun -a" in cli.ran


def _handover_outputs(folder: str) -> dict[str, str]:
    """SPEC-026 R3: the three reads as captured on one lab array."""
    from alletra_onboard.application.documents import handover

    fixtures = FIX.parent
    files = dict(zip((cmd for _a, cmd in handover.READS), ("showdate.txt", "showalert_d.txt", "showsys_space.txt"),
                     strict=True))
    return {cmd: (fixtures / "handover" / folder / name).read_text(encoding="utf-8").split("\n", 1)[1]
            for cmd, name in files.items()}


def test_collect_reads_the_handover_reports_after_the_others_and_no_system_reporter(monkeypatch):
    """2026-11-19, the owner's decision: performance removed from the as-built, so no srstat* read is sent."""
    from alletra_onboard.application.documents import collect, handover
    from alletra_onboard.domain.shared import EndpointCreds

    cli = _Cli(outputs=_handover_outputs("VZ"))
    monkeypatch.setattr(collect, "make_array_cli", lambda creds: cli)
    fields = collect.collect_array(EndpointCreds(host="10.0.0.1", username="u", password="p"), collect.CollectorClients())
    data = AsBuiltSnapshot.model_validate(fields)
    assert cli.ran[-3:] == ["showdate", "showalert -d", "showsys -space"]   # after every existing read, in R3's order
    assert not any(c.startswith(("srstat", "stat", "setalert", "removealert")) for c in cli.ran)
    assert data.showalert_d.startswith("Id ") and "31 alerts" in data.showalert_d
    assert data.showdate.startswith("Node Date")
    assert data.handover_read_at is not None and data.read_errors == {}
    assert [cmd for _a, cmd in handover.READS] == cli.ran[-3:]


def test_a_refused_handover_read_lands_in_read_errors_and_the_others_still_read(monkeypatch):
    """SPEC-026 R8: an older OS, or the client, refuses one read; the rest of the section still reads."""
    from alletra_onboard.adapters.array.cli_client import ArrayCliError
    from alletra_onboard.application.documents import collect, handover
    from alletra_onboard.domain.shared import EndpointCreds

    class _Refusing(_Cli):
        def run(self, cmd, timeout=None):
            if cmd == "showsys -space":
                self.ran.append(cmd)
                raise ArrayCliError("Error: Invalid option -space")
            return super().run(cmd, timeout)

    cli = _Refusing(outputs=_handover_outputs("VZ"))
    monkeypatch.setattr(collect, "make_array_cli", lambda creds: cli)
    fields = collect.collect_array(EndpointCreds(host="10.0.0.1", username="u", password="p"), collect.CollectorClients())
    data = AsBuiltSnapshot.model_validate(fields)
    assert data.read_errors == {handover.SPACE: "ArrayCliError: Error: Invalid option -space"}
    assert data.showsys_space == "" and cli.ran[-3:] == [cmd for _a, cmd in handover.READS]   # the rest still ran
    reads = handover.read_from(data)
    assert set(reads.errors) == {handover.SPACE} and reads.space is None
    assert len(reads.alerts) == 31 and reads.clock is not None


def test_run_records_take_the_latest_event_of_each_type():
    from types import SimpleNamespace

    from alletra_onboard.application.documents import collect

    def ev(t, data, ts):
        return SimpleNamespace(event_type=t, data=data, created_at=ts)

    events = [
        ev("zoning.plan", {"plan": {"fabrics": [], "v": 1}}, "t1"),
        ev("zoning.plan", {"plan": {"fabrics": [], "v": 2}}, "t2"),
        ev("zoning.previewed", {"report": {"proper": False}}, "t3"),
        ev("zoning.proper", {"report": {"proper": True}}, "t4"),
        ev("zoning.rendered", {"commands": {"F1": ["cfgsave"]}}, "t5"),
        ev("storage.previewed", {"plan": {"actions": []}}, "t6"),
        ev("storage.applied", {"result": {"outcomes": []}}, "t7"),
        ev("storage.paths.verified", {"verification": {"hosts": []}}, "t8"),
    ]
    coord = SimpleNamespace(list_events=lambda run_id: events, list_commands=lambda run_id, since=0: [])
    data = AsBuiltSnapshot.model_validate(collect.collect_run_records(coord.list_events("r1"), coord.list_commands("r1")))
    assert data.zoning_plan == {"fabrics": [], "v": 2}
    assert data.zoning_report == {"proper": True}               # the later check wins, whichever type
    assert data.zoning_rendered == {"commands": {"F1": ["cfgsave"]}}
    assert data.provisioning_plan == {"actions": []}
    assert data.provisioning_result == {"outcomes": []} and data.provisioning_applied_at == "t7"
    assert data.path_verification == {"hosts": []}


# ------------------------------------------------------------------ R8 — allowlist

def test_showhostset_and_showvvset_are_allowlisted_and_nothing_else_changed():
    from alletra_onboard.adapters.array.cli_client import ALLOWED_COMMANDS

    assert "showhostset" in ALLOWED_COMMANDS and "showvvset" in ALLOWED_COMMANDS
    assert not any(c.startswith(("create", "remove", "set")) for c in ALLOWED_COMMANDS)


def test_compression_column_reads_yes_no_or_dash(tmp_path):
    out, _ = _render(_array_data())
    doc, _ = _read(out)
    vols = _tables_by_header(doc)[("Volume", "Provisioning", "Dedup", "Compression", "Size (GiB)", "CPG", "Snapshots", "VV set")]
    by = {r[0]: r for r in vols}
    assert by["zz_t2_vol02"][3] == "Yes (v2)" and by["zz_t2_vol01"][3] == "No"


def test_run_records_union_removals_from_every_apply():
    from types import SimpleNamespace

    from alletra_onboard.application.documents import collect

    def ev(t, data, ts):
        return SimpleNamespace(event_type=t, data=data, created_at=ts)

    events = [
        ev("storage.applied", {"result": {"outcomes": [], "removals": [{"kind": "volume", "name": "v1", "command": "removevv -f v1"}]}}, "t1"),
        ev("storage.applied", {"result": {"outcomes": [], "removals": [{"kind": "host", "name": "h2", "command": "removehost h2"}]}}, "t2"),
    ]
    coord = SimpleNamespace(list_events=lambda run_id: events, list_commands=lambda run_id, since=0: [])
    data = AsBuiltSnapshot.model_validate(collect.collect_run_records(coord.list_events("r1"), coord.list_commands("r1")))
    assert [r["command"] for r in data.provisioning_removals] == ["removevv -f v1", "removehost h2"]


def test_run_records_include_the_removals_of_a_failed_apply():
    """SPEC-007 R6: what a failed apply made is undone like the rest; a retry calls those objects Exists."""
    from types import SimpleNamespace

    from alletra_onboard.application.documents import collect

    def ev(t, data, ts):
        return SimpleNamespace(event_type=t, data=data, created_at=ts)

    events = [
        ev("storage.apply.failed", {"result": {"outcomes": [], "error": "Stopped while creating volume v2: HTTP 400",
                                               "removals": [{"kind": "volume", "name": "v1", "command": "removevv -f v1"}]}}, "t1"),
        ev("storage.applied", {"result": {"outcomes": [], "removals": [{"kind": "volume", "name": "v2", "command": "removevv -f v2"}]}}, "t2"),
    ]
    coord = SimpleNamespace(list_events=lambda run_id: events, list_commands=lambda run_id, since=0: [])
    data = AsBuiltSnapshot.model_validate(collect.collect_run_records(coord.list_events("r1"), coord.list_commands("r1")))
    assert [r["command"] for r in data.provisioning_removals] == ["removevv -f v1", "removevv -f v2"]
    assert data.provisioning_result["removals"][0]["command"] == "removevv -f v2"      # the newest apply's record

    coord_failed = SimpleNamespace(list_events=lambda run_id: events[:1], list_commands=lambda run_id, since=0: [])
    only_failed = AsBuiltSnapshot.model_validate(collect.collect_run_records(coord_failed.list_events("r1"), coord_failed.list_commands("r1")))
    assert only_failed.provisioning_result["error"].startswith("Stopped while creating volume v2")
    assert [r["command"] for r in only_failed.provisioning_removals] == ["removevv -f v1"]


def test_no_device_fingerprints_section_when_the_run_reached_no_device(tmp_path):
    out, _ = _render(_array_data())
    doc, _text = _read(out)
    assert ("Heading 1", "Device fingerprints") not in _headings(doc)
