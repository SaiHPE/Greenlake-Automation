"""SPEC-018 — the as-built documents what the run replicated, read back from both arrays. Each test
cites the requirement it proves. Array states come from `tests/fixtures/rc_pair/` (D22U27 <-> E18U31):
`after_apply/` (the sync run, 2026-10-09 22:07) and `after_apply_periodic_ui/` (the UI periodic run,
2026-10-10 15:4x); the plan and result JSON from `after_apply_periodic/`."""

from __future__ import annotations

import io
import json
from pathlib import Path

import docx
from docx.oxml.ns import qn
from pydantic import SecretStr

from alletra_onboard.application.documents.compose import render_document
from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot
from alletra_onboard.application.replication.read import read_array
from alletra_onboard.domain.asbuilt import documents_for
from alletra_onboard.domain.shared import EndpointCreds
from alletra_onboard.domain.workflow import RunMode

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "rc_pair"
_RACK13 = Path(__file__).resolve().parents[1] / "fixtures" / "rack13_array"
_SHOWVV_A = "Name VSize_MB\nzz_rc_vol01 1024\nzz_rc_test_v01 1024\n300gb 307200\nTest 1024\n"


class _Cli:
    """The rc_pair fixtures as an array: `showrcopy*`/`showvvset` from `capture`, the rest from the 10-07 set."""

    def __init__(self, array: str, capture: str, *, showvv: str = "", fail: bool = False) -> None:
        self.array, self.capture, self.showvv, self.fail = array, capture, showvv, fail

    def __enter__(self):
        if self.fail:
            from alletra_onboard.domain.errors import ArrayCliError

            raise ArrayCliError("Login failed")
        return self

    def __exit__(self, *exc):
        return None

    def run(self, command: str, timeout=None) -> str:
        if command.startswith("showvv "):
            return self.showvv
        name = command.replace(" -", "_").replace(" ", "_") + ".txt"
        if command.startswith("showrcopy") or command == "showvvset":
            return (_FIXTURES / self.capture / self.array / name).read_text(encoding="utf-8")
        return (_FIXTURES / self.array / name).read_text(encoding="utf-8")


def _creds(host: str) -> EndpointCreds:
    return EndpointCreds(host=host, username="3paradm", password=SecretStr("pw"))


def _views(capture: str, *, peer_fails: bool = False):
    a = read_array(_creds("10.64.122.99"), array_cli_factory=lambda c: _Cli("D22U27", capture, showvv=_SHOWVV_A))
    b = read_array(_creds("10.64.154.190"), array_cli_factory=lambda c: _Cli("E18U31", capture, showvv="Name VSize_MB\n", fail=peer_fails))
    return a, b


def _periodic_json(name: str) -> dict:
    return json.loads((_FIXTURES / "after_apply_periodic" / name).read_text(encoding="utf-8"))


def _tab(mode: str = "async") -> dict:
    return {"peer_host": "10.64.154.190", "failover_test": True,
            "rows": [{"vvset": "zz_rc_vvs", "mode": mode, "rpo_minutes": 10 if mode == "async" else None, "peer_cpg": "SSD_r6"}]}


def _data(**over) -> AsBuiltSnapshot:
    def fx(n: str) -> str:
        return (_RACK13 / n).read_text(encoding="utf-8")

    data = AsBuiltSnapshot(customer="ACME", serial_no="CZ2D320BT1", name="AlletraMP_D22U27",
                       showhost_d=fx("showhost_d.txt"), showhostset=fx("showhostset.txt"), showvv=fx("showvv.txt"),
                       showvvset=fx("showvvset.txt"), showvlun_t=fx("showvlun_t.txt"), showvlun_a=fx("showvlun_a.txt"))
    return data.model_copy(update=over) if over else data


def _render(snap: AsBuiltSnapshot, mode: RunMode = RunMode.REPLICATE) -> tuple[bytes, list[str]]:
    return render_document(documents_for(mode, [])[-1], snap)


def _read(src):
    doc = docx.Document(io.BytesIO(src)) if isinstance(src, bytes) else docx.Document(str(src))
    return doc, "".join(t.text or "" for t in doc.element.body.iter(qn("w:t")))


def _h1(doc) -> list[str]:
    return [p.text.strip() for p in doc.paragraphs if p.style is not None and p.style.name == "Heading 1"]


def _tables(doc) -> dict[tuple[str, ...], list[list[str]]]:
    out: dict[tuple[str, ...], list[list[str]]] = {}
    for t in doc.tables:
        rows = [[c.text.strip() for c in r.cells] for r in t.rows]
        out.setdefault(tuple(rows[0]), []).extend(rows[1:])
    return out


# ------------------------------------------------------------------ R4: without replication step, no replication doc

def test_a_run_without_a_replication_step_produces_only_dzp():
    plans = documents_for(RunMode.PROVISION_ONLY, [])
    assert len(plans) == 1
    out, _ = render_document(plans[0], _data())
    doc, _text = _read(out)
    h1 = _h1(doc)
    assert "Storage provisioning" in h1
    assert "Remote Copy configuration" not in h1 and "Failover validation" not in h1 and "Change record" not in h1


# ------------------------------------------------------------------ R1 + R3: RCIP As-Built on R4 template

def test_replication_asbuilt_renders_panduranga_structure_and_live_readback(tmp_path):
    a, b = _views("after_apply_periodic_ui")
    result, plan = _periodic_json("result.json"), _periodic_json("plan.json")
    out, warnings = _render(
        _data(
            site="DC-1",
            mgmt_ip="10.64.122.99",
            netmask="255.255.248.0",
            gateway="10.64.127.254",
            ntp="10.64.122.1",
            dns="10.64.122.2",
            replication_peer_network={
                "mgmt_ip": "10.64.154.190",
                "netmask": "255.255.248.0",
                "gateway": "10.64.159.254",
                "ntp": "10.64.122.1",
                "dns": "10.64.122.2",
            },
            replication_tab=_tab(),
            replication_plan=plan,
            replication_result=result,
            replication_primary=a,
            replication_peer=b,
        ),
    )
    doc, text = _read(out)
    assert not [w for w in warnings if "replication" in w.lower() or "placeholder" in w.lower()]
    h1 = _h1(doc)
    for required in (
        "Document revision history",
        "Proprietary notice",
        "Acronyms and definitions",
        "Introduction",
        "HPE Alletra Storage MP B10000 architecture",
        "Remote Copy configuration",
        "CLI configuration reference",
        "Operational runbook — failover, failback and group management",
        "Monitoring and observability model",
        "Appendix A — Reference guides",
        "Sign-off",
    ):
        assert required in h1, f"missing H1 {required!r}"
    assert "Change record" not in h1
    assert "What was run, in order" not in text and "To remove what this run created" not in text

    tables = _tables(doc)
    sys_cfg = {r[0]: (r[1], r[2]) for r in tables[("Parameter", "Primary array", "Secondary array")]}
    assert sys_cfg["Hostname"] == ("AlletraMP_D22U27", "AlletraMP_E18U31")
    assert sys_cfg["Serial #"] == ("CZ2D320BT1", "CZ2D3209YV")
    assert sys_cfg["OS version"] == ("10.5.0", "10.5.0")
    assert sys_cfg["IP address"] == ("10.64.122.99", "10.64.154.190")
    assert sys_cfg["RCIP port"] == ("0:4:3 & 1:4:3", "0:4:3 & 1:4:3")
    assert sys_cfg["RCIP detail"] == ("10.54.122.92 | 10.54.122.93", "10.54.154.192 | 10.54.154.193")

    links = tables[("Array", "Target", "Policy", "Link (port → peer address)", "Status")]
    assert links == [
        ["AlletraMP_D22U27", "AlletraMP_E18U31", "mirror_config", "0:4:3 → 10.54.154.192", "Up"],
        ["AlletraMP_D22U27", "AlletraMP_E18U31", "mirror_config", "1:4:3 → 10.54.154.193", "Up"],
        ["AlletraMP_E18U31", "AlletraMP_E18U31", "mirror_config", "0:4:3 → 10.54.122.92", "Up"],
        ["AlletraMP_E18U31", "AlletraMP_E18U31", "mirror_config", "1:4:3 → 10.54.122.93", "Up"],
    ]

    groups = tables[("Replication group", "Volumes", "Mode", "Frequency / RPO", "Policies", "Role (Primary / Secondary)", "Status")]
    assert [r[0] for r in groups] == ["zz_rc_test_rcg", "zz_rc_vvs_rcg"]
    assert groups[0][2] == "Periodic" and groups[1][3] == "RPO 10 min (period 5m)"
    assert groups[0][5] == "Primary / Secondary"

    volumes = tables[("Group", "Primary volume", "Size (GiB)", "Secondary volume", "Sync status", "Last sync")]
    assert volumes == [
        ["zz_rc_test_rcg", "zz_rc_test_v01", "1", "zz_rc_test_v01", "Synced", "2026-10-10 15:42:48 IST"],
        ["zz_rc_vvs_rcg", "zz_rc_vol01", "1", "zz_rc_vol01", "Synced", "2026-10-10 15:42:48 IST"],
    ]
    assert "<group>" not in text
    assert ("Documentation", "Link") in tables
    assert ("Role", "Name", "Title", "Date", "Signature") in tables


def test_sync_run_lists_every_live_group_without_splitting_by_tool_activity(tmp_path):
    a, b = _views("after_apply")
    out, _ = _render(_data(site="DC-1", replication_tab=_tab("sync"), replication_primary=a, replication_peer=b))
    doc, text = _read(out)
    tables = _tables(doc)
    groups = tables[("Replication group", "Volumes", "Mode", "Frequency / RPO", "Policies", "Role (Primary / Secondary)", "Status")]
    group_names = [r[0] for r in groups]
    for expected in ("zz_rc_vvs_rcg", "zz_rc_test_rcg", "300gb", "APP_Test", "Test-RCG"):
        assert expected in group_names
    assert "this run did not configure" not in text
    assert "To remove what this run created" not in text


# ------------------------------------------------------------------ R3: the peer cannot be read

def test_an_unreadable_peer_is_named_and_the_document_is_still_produced(tmp_path):
    a, b = _views("after_apply_periodic_ui", peer_fails=True)
    out, warnings = _render(
        _data(site="DC-1", replication_tab=_tab(), replication_primary=a, replication_peer=b),
    )
    doc, text = _read(out)
    assert any("could not read the peer array" in w for w in warnings)
    assert "Secondary array read note (10.64.154.190): Could not read 10.64.154.190" in text
    tables = _tables(doc)
    sys_cfg = {r[0]: (r[1], r[2]) for r in tables[("Parameter", "Primary array", "Secondary array")]}
    assert sys_cfg["Remote Copy status"][1] == "Could not be read"
    assert "No active Remote Copy partnership" in text
    groups = tables[("Replication group", "Volumes", "Mode", "Frequency / RPO", "Policies", "Role (Primary / Secondary)", "Status")]
    assert groups[0][5] == "Primary / Could not be read"


def test_empty_groups_still_renders_clean_table_and_partnership(tmp_path):
    a, b = _views("after_apply")
    a.groups = []
    out, _ = _render(_data(site="DC-1", replication_tab=_tab(), replication_primary=a, replication_peer=b))
    doc, text = _read(out)
    assert "Active partnership confirmed" in text
    assert "No Remote Copy groups are currently configured on AlletraMP_D22U27." in text
    assert ("Replication group name", "Volume name(s)", "Mode", "Frequency / RPO", "Status") in _tables(doc)


def test_run_records_take_the_replication_plan_report_and_result():
    from types import SimpleNamespace

    from alletra_onboard.application.documents import collect

    def ev(t, data, ts):
        return SimpleNamespace(event_type=t, data=data, created_at=ts)

    events = [
        ev("replication.previewed", {"report": {"findings": ["x"]}, "plan": {"actions": [], "v": 1}}, "t1"),
        ev("replication.previewed", {"report": {"findings": []}, "plan": {"actions": [], "v": 2}}, "t2"),
        ev("replication.apply.failed", {"result": {"outcomes": [], "error": "boom"}}, "t3"),
        ev("replication.applied", {"result": {"outcomes": [{"kind": "group"}], "error": None}}, "t4"),
    ]
    coord = SimpleNamespace(list_events=lambda run_id: events, list_commands=lambda run_id, since=0: [])
    data = AsBuiltSnapshot.model_validate(collect.collect_run_records(coord.list_events("r1"), coord.list_commands("r1")))
    assert data.replication_plan == {"actions": [], "v": 2} and data.replication_report == {"findings": []}
    assert data.replication_result == {"outcomes": [{"kind": "group"}], "error": None}
    assert data.replication_applied_at == "t4"


def test_run_records_merge_the_removal_sets_of_every_apply_newest_first():
    """SPEC-021: the partnership apply comes first and the groups apply second; the removal set lists
    the groups first (removercopytarget refuses while a group still uses the target), each line once."""
    from types import SimpleNamespace

    from alletra_onboard.application.documents import collect

    def ev(t, result):
        return SimpleNamespace(event_type=t, data={"result": result}, created_at="t")

    partnership = {"outcomes": [], "removals_a": ["removercopytarget PRIMERA630R11U22", "stoprcopy -f -stopgroups -clear",
                                                  "controlport rcip delete -f 0:4:4"],
                   "removals_b": ["removercopytarget rack13-ARCUS"]}
    groups = {"outcomes": [], "removals_a": ["stoprcopygroup -f g", "removercopygroup -f g"],
              "removals_b": ["removevvset -f g_rc", "removevv -f v1"]}
    events = [ev("replication.applied", partnership), ev("replication.applied", groups)]
    coord = SimpleNamespace(list_events=lambda run_id: events, list_commands=lambda run_id, since=0: [])
    data = AsBuiltSnapshot.model_validate(collect.collect_run_records(coord.list_events("r1"), coord.list_commands("r1")))
    assert data.replication_removals_a == ["stoprcopygroup -f g", "removercopygroup -f g", "removercopytarget PRIMERA630R11U22",
                                           "stoprcopy -f -stopgroups -clear", "controlport rcip delete -f 0:4:4"]
    assert data.replication_removals_b == ["removevvset -f g_rc", "removevv -f v1", "removercopytarget rack13-ARCUS"]


def test_replication_page_breaks_follow_smart_chapter_rules(tmp_path):
    a, b = _views("after_apply_periodic_ui")
    out, _ = _render(_data(site="DC-1", replication_tab=_tab(), replication_primary=a, replication_peer=b, failover_record=_failover_record()))
    doc, _ = _read(out)
    h1 = {p.text.strip(): p for p in doc.paragraphs if p.style.name == "Heading 1"}
    assert h1["Remote Copy configuration"].paragraph_format.page_break_before is True
    assert h1["Appendix A — Reference guides"].paragraph_format.page_break_before is True
    assert h1["Monitoring and observability model"].paragraph_format.page_break_before is not True
    assert h1["Failover validation"].paragraph_format.page_break_before is not True
    assert h1["Sign-off"].paragraph_format.page_break_before is not True
    # Failover validation appears before Appendix A and Sign-off
    order = _h1(doc)
    assert order.index("Failover validation") < order.index("Appendix A — Reference guides") < order.index("Sign-off")


# ------------------------------------------------------------------ SPEC-017 R6: the failover record

def _side(array, group, role, status, last=""):
    return {"array": array, "group": group, "present": True, "role": role, "status": status, "mode": "async", "volumes": 1, "synced": 1, "last_sync": last}


def _failover_record(result="passed", **over) -> dict:
    p, s = "AlletraMP_D22U27", "AlletraMP_E18U31"
    rec = {
        "group": "zz_rc_test_rcg", "peer_group": "zz_rc_test_rcg.r188150", "mode": "async", "primary_array": p, "peer_array": s,
        "started_at": "2026-10-10T10:20:00+00:00", "ended_at": "2026-10-10T10:26:30+00:00", "result": result, "failed_step": None,
        "time_to_failover_s": 6.2, "time_to_synced_s": 41.0,
        "data_loss_bound": "last sync before failover 2026-10-10 15:42:48 IST; failover completed at 2026-10-10 10:20:40 UTC",
        "observed_state": "", "recovery_action": "", "error": None,
        "steps": [
            {"seq": 0, "title": "Read both arrays", "where": "-", "action": "(read)", "cli": "", "started_at": "2026-10-10T10:20:00+00:00", "seconds": 5.1,
             "primary": _side(p, "zz_rc_test_rcg", "Primary", "Started", "2026-10-10 15:42:48 IST"), "peer": _side(s, "zz_rc_test_rcg.r188150", "Secondary", "Started"), "outcome": "ok"},
            {"seq": 1, "title": "Stop the group", "where": "P", "cli": "stoprcopygroup -f zz_rc_test_rcg", "started_at": "2026-10-10T10:20:06+00:00", "seconds": 3.0,
             "primary": _side(p, "zz_rc_test_rcg", "Primary", "Stopped"), "peer": _side(s, "zz_rc_test_rcg.r188150", "Secondary", "Stopped"), "outcome": "ok"},
            {"seq": 2, "title": "Fail over to the peer", "where": "S", "cli": "setrcopygroup failover -f zz_rc_test_rcg.r188150", "started_at": "2026-10-10T10:20:34+00:00", "seconds": 6.2,
             "primary": _side(p, "zz_rc_test_rcg", "Primary", "Stopped"), "peer": _side(s, "zz_rc_test_rcg.r188150", "Primary-Rev", "Stopped"), "outcome": "ok"},
            {"seq": 6, "title": "Restore the natural direction", "where": "S", "cli": "setrcopygroup restore -f zz_rc_test_rcg.r188150", "started_at": "2026-10-10T10:26:00+00:00", "seconds": 30.0,
             "primary": _side(p, "zz_rc_test_rcg", "Primary", "Started"), "peer": _side(s, "zz_rc_test_rcg.r188150", "Secondary", "Started"), "outcome": "ok"},
        ],
    }
    rec.update(over)
    return rec


def test_a_passed_failover_test_renders_the_step_table_timings_and_bound(tmp_path):
    a, b = _views("after_apply_periodic_ui")
    out, _ = _render(_data(site="DC-1", replication_tab=_tab(), replication_primary=a, replication_peer=b, failover_record=_failover_record()))
    doc, text = _read(out)
    assert "Result: Passed." in text
    assert "Remote Copy group zz_rc_test_rcg (async) on AlletraMP_D22U27 (Primary), paired with zz_rc_test_rcg.r188150 on AlletraMP_E18U31 (Secondary)." in text
    assert "the peer took over (Primary-Rev) 6.2 s after the failover was issued; every volume was Synced again 41 s after the recover" in text
    assert "Data-loss bound (asynchronous): last sync before failover 2026-10-10 15:42:48 IST" in text
    rows = _tables(doc)[("#", "Step", "Array", "CLI equivalent", "Started", "Duration", "Primary after", "Secondary after", "Outcome")]
    assert rows[1] == ["1", "Stop the group", "P", "stoprcopygroup -f zz_rc_test_rcg", "2026-10-10 10:20 UTC", "3 s",
                       "Primary/Stopped · 1/1 Synced", "Secondary/Stopped · 1/1 Synced", "OK"]
    assert rows[2][7] == "Primary-Rev/Stopped · 1/1 Synced"
    assert rows[0][6] == "Primary/Started · 1/1 Synced · last sync 2026-10-10 15:42:48 IST"
    assert "returned to its starting state" in text


def test_a_failed_failover_test_names_the_step_the_state_and_the_way_back(tmp_path):
    a, b = _views("after_apply_periodic_ui")
    rec = _failover_record(result="failed", failed_step=4, time_to_synced_s=None,
                           error="AlletraMP_E18U31 refused the recover: HTTP 403 INV_OPERATION_RCOPY_GROUP_ROLE_CONFLICT",
                           observed_state="AlletraMP_D22U27: Primary/Stopped · 1/1 Synced · AlletraMP_E18U31: Primary-Rev/Stopped · 1/1 Synced",
                           recovery_action="On AlletraMP_E18U31: setrcopygroup recover -f zz_rc_test_rcg.r188150 ; then setrcopygroup restore -f zz_rc_test_rcg.r188150")
    rec["steps"][3]["outcome"] = "skipped"
    out, _ = _render(_data(site="DC-1", replication_tab=_tab(), replication_primary=a, replication_peer=b, failover_record=rec))
    doc, text = _read(out)
    assert "Result: Failed at step 4." in text
    assert "Stopped: AlletraMP_E18U31 refused the recover" in text
    assert "Observed state when stopped: AlletraMP_D22U27: Primary/Stopped" in text
    i = text.index("Recommended CLI recovery sequence:")
    assert text.index("On AlletraMP_E18U31: setrcopygroup recover -f zz_rc_test_rcg.r188150", i) > i
    rows = _tables(doc)[("#", "Step", "Array", "CLI equivalent", "Started", "Duration", "Primary after", "Secondary after", "Outcome")]
    assert rows[3][8] == "Skipped" and "returned to its starting state" not in text


def test_run_records_take_the_failover_record_from_either_event():
    from types import SimpleNamespace

    from alletra_onboard.application.documents import collect

    def ev(t, data, ts):
        return SimpleNamespace(event_type=t, data=data, created_at=ts)

    events = [ev("failover.failed", {"record": {"result": "failed", "failed_step": 2}}, "t1"),
              ev("failover.completed", {"record": {"result": "passed"}}, "t2")]
    coord = SimpleNamespace(list_events=lambda run_id: events, list_commands=lambda run_id, since=0: [])
    data = AsBuiltSnapshot.model_validate(collect.collect_run_records(coord.list_events("r1"), coord.list_commands("r1")))
    assert data.failover_record == {"result": "passed"}


# ------------------------------------------------------------------ BL-64: every volume and the settings (showrcopy -d)

def _details(capture: str) -> dict:
    from alletra_onboard.application.replication.read import parse_showrcopy_detail

    text = (_FIXTURES / capture / "D22U27" / "showrcopy_d_groups.txt").read_text(encoding="utf-8")
    return {g.name: g for g in parse_showrcopy_detail(text)}


def test_each_group_gets_its_settings_and_every_volume_from_showrcopy_d(tmp_path):
    """Show all volumes in each Remote Copy group including settings from showrcopy -d."""
    a, b = _views("after_apply_periodic_ui")
    details = _details("after_apply_periodic_ui")
    out, warnings = _render(
        _data(site="DC-1", replication_tab=_tab(), replication_primary=a, replication_peer=b,
              replication_details={g: details[g] for g in ("zz_rc_vvs_rcg", "zz_rc_test_rcg")}))
    doc, text = _read(out)
    assert not [w for w in warnings if "replication" in w.lower() or "showrcopy" in w]
    for g in ("zz_rc_vvs_rcg", "zz_rc_test_rcg"):
        assert f"Group detail: {g}" in text
    settings = [t for t in doc.tables if t.rows[0].cells[0].text.strip() == "Setting"]
    assert len(settings) == 2
    tables = _tables(doc)
    volumes = tables[("Primary volume (ID)", "Secondary volume (ID)", "Sync status", "Last sync", "Resync snapshot", "Volume set (primary / secondary)")]
    v = details["zz_rc_vvs_rcg"].volumes[0]
    assert [f"zz_rc_vol01 ({v.local_id})", f"zz_rc_vol01 ({v.remote_id})", "Synced", v.last_sync,
            v.resync_snapshot, "zz_rc_vvs / —"] in volumes
    assert len(volumes) == 2
    assert ("Group", "Primary volume", "Size (GiB)", "Secondary volume", "Sync status", "Last sync") not in tables


def test_a_group_whose_showrcopy_d_failed_keeps_the_short_list_and_warns(tmp_path):
    a, b = _views("after_apply_periodic_ui")
    details = _details("after_apply_periodic_ui")
    out, warnings = _render(
        _data(site="DC-1", replication_tab=_tab(), replication_primary=a, replication_peer=b,
              replication_details={"zz_rc_vvs_rcg": details["zz_rc_vvs_rcg"]},
              replication_details_errors={"zz_rc_test_rcg": "ArrayCliError: timed out"}))
    doc, _text = _read(out)
    assert any("zz_rc_test_rcg" in w and "timed out" in w for w in warnings)
    short = _tables(doc)[("Group", "Primary volume", "Size (GiB)", "Secondary volume", "Sync status", "Last sync")]
    assert [r[0] for r in short] == ["zz_rc_test_rcg"]


def test_the_document_reads_showrcopy_d_for_all_live_groups():
    from alletra_onboard.application.documents.asbuilt_replication import rc_group_names

    a, _b = _views("after_apply_periodic_ui")
    assert rc_group_names(_data(replication_primary=a)) == ["zz_rc_test_rcg", "zz_rc_vvs_rcg"]
