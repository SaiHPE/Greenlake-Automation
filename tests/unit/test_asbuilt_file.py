"""SPEC-028 R3: the as-built's File service section, read when the document is made, from the
Unified File captures (`tests/fixtures/unified_file/`): D22U27 (four File ports, the service on,
three file systems and shares) and rack13-ARCUS (no File ports, the service off: no section)."""

from __future__ import annotations

from alletra_onboard.adapters.array.wsapi_v3_client import V3Answer
from alletra_onboard.application.documents import collect
from alletra_onboard.application.documents.compose import render_document
from alletra_onboard.application.unified_file.read import SESSION_REFUSED, read_array_file
from alletra_onboard.domain.asbuilt import documents_for
from alletra_onboard.domain.shared import EndpointCreds
from alletra_onboard.domain.workflow import RunMode
from tests.unit.test_asbuilt_replication import _data, _h1, _read, _tables
from tests.unit.test_unified_file_read import CapturedCli, CapturedV3


def _file_data(array: str, v3: CapturedV3 | None = None):
    ports, report = read_array_file(CapturedCli(array), v3 or CapturedV3(array))
    return _data(file_ports=ports, file_report=report)


def _render_full(snap):
    return render_document(documents_for(RunMode.BOTH, [])[-1], snap)


def test_the_section_shows_the_service_ports_file_systems_and_shares_with_their_clients():
    raw, warnings = _render_full(_file_data("d22u27"))
    doc, text = _read(raw)
    assert _h1(doc)[-2:] == ["File service", "Change record"]
    assert not [w for w in warnings if "file" in w.lower()]
    section = text.split("File service", 1)[1].split("Change record")[0]
    assert ("File service: on, running on 2 of 2 nodes. Capacity for file: 5.6 TiB, 250 GiB used, "
            "5.3 TiB available.") in section
    tables = _tables(doc)
    assert tables[("Port", "Address", "Gateway", "VLAN", "MTU", "Link")] == [
        ["0:4:1", "10.54.90.70/21", "10.54.95.254", "untagged", "1500", "up (ready)"],
        ["0:4:2", "10.54.90.71/21", "10.54.95.254", "untagged", "1500", "up (ready)"],
        ["1:4:1", "10.54.90.73/21", "10.54.95.254", "untagged", "1500", "up (ready)"],
        ["1:4:2", "10.54.90.74/21", "10.54.95.254", "untagged", "1500", "up (ready)"],
    ]
    assert tables[("File system", "Size", "Data reduction", "Shares", "Owner node", "State")] == [
        ["fs01", "99.9 GiB", "No", "1", "0", "normal"],
        ["lab_100", "99.9 GiB", "No", "1", "0", "normal"],
        ["testfile", "49.9 GiB", "Yes", "1", "0", "normal"],
    ]
    assert tables[("Share", "File system", "Client group", "Clients", "Mount", "Protocol", "State")] == [
        ["share01", "fs01", "fs01", "* rw root_squash", "10.54.90.70:/file/fs01/share01", "NFS", "normal"],
        ["Lab_test", "lab_100", "lab_100", "* rw root_squash", "10.54.90.70:/file/lab_100/Lab_test", "NFS", "normal"],
        ["test1", "testfile", "test1", "* rw root_squash", "10.54.90.71:/file/testfile/test1", "NFS", "normal"],
    ]
    assert "A client of * is any host that can reach the File ports." in section


def test_an_array_without_file_ports_and_its_service_off_has_no_section():
    data = _file_data("rack13")
    assert (data.file_ports, data.file_report) == ([], None)
    raw, warnings = _render_full(data)
    doc, _text = _read(raw)
    assert "File service" not in _h1(doc)
    assert not [w for w in warnings if "file" in w.lower()]


def test_a_refused_read_keeps_the_ports_says_why_and_warns():
    v3 = CapturedV3("d22u27", answers={"filesystems": V3Answer(401, {"message": {"key": "INVALID_SESSION_KEY"}})})
    raw, warnings = _render_full(_file_data("d22u27", v3))
    doc, text = _read(raw)
    section = text.split("File service")[-1].split("Change record")[0]
    assert SESSION_REFUSED in section
    tables = _tables(doc)
    assert len(tables[("Port", "Address", "Gateway", "VLAN", "MTU", "Link")]) == 4
    assert not any(h[0] in ("File system", "Share") for h in tables)
    assert f"The File service section lists only the File ports: {SESSION_REFUSED}" in warnings


def test_a_read_that_failed_is_named_in_the_section_and_the_warnings():
    raw, warnings = _render_full(_data(file_read_error="ArrayCliError: showport -file failed"))
    doc, text = _read(raw)
    assert _h1(doc)[-2:] == ["File service", "Change record"]
    assert "The file side could not be read: ArrayCliError: showport -file failed" in text
    assert any(w.startswith("The file side could not be read (ArrayCliError") for w in warnings)


def test_the_step_reads_the_file_side_in_its_own_ssh_session_with_the_runs_credential(monkeypatch):
    seen = []
    cli = CapturedCli("d22u27")
    monkeypatch.setattr(collect, "make_array_cli", lambda creds: cli)
    clients = collect.CollectorClients(wsapi_v3=lambda creds: seen.append(creds) or CapturedV3("d22u27"))
    creds = EndpointCreds(host="10.64.122.99", username="3paradm", password="pw")
    fields = collect.collect_array(creds, clients)
    assert [s.name for s in fields["file_report"].shares] == ["share01", "Lab_test", "test1"]
    assert len(fields["file_ports"]) == 4 and fields["file_read_error"] == ""
    assert [(c.host, c.username, c.password.get_secret_value()) for c in seen] == [("10.64.122.99", "3paradm", "pw")]
    assert {"showport -file", "showsys"} <= set(cli.sent)


def test_a_file_read_that_raises_never_stops_the_document():
    def boom(cli, v3):
        raise RuntimeError("showport -file: neither a File port nor the array's no-port answer")
    creds = EndpointCreds(host="10.64.122.99", username="3paradm", password="pw")
    assert collect.collect_file(CapturedCli("d22u27"), creds, read_file=boom, wsapi_v3_factory=lambda creds: None) == (
        [], None, "RuntimeError: showport -file: neither a File port nor the array's no-port answer")
