"""Unit tests for the write-scoped array-port SSH client (ADR 0017 amended 2026-11-17, ADR 0025)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import SecretStr

from alletra_onboard.adapters import command_log
from alletra_onboard.adapters.array.cli_client import refusal as read_refusal
from alletra_onboard.adapters.array.port_cli_client import (
    ArrayPortCliClient,
    port_object_refusal,
    port_write_refusal,
)
from alletra_onboard.domain.approval import Approval, ApprovalError
from alletra_onboard.domain.errors import ArrayCliError, ArrayCliRefused
from alletra_onboard.domain.plan_objects import IscsiVlanTarget, PortPlanObjects
from alletra_onboard.domain.shared import EndpointCreds

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "iscsi_vlan"
ARRAY = EndpointCreds(host="10.132.30.121", username="3paradm", password=SecretStr("top-secret-pw"))

TARGET_A = IscsiVlanTarget(nsp="0:4:2", vlan_id=2999, ip="192.0.2.10", netmask="255.255.255.0")
TARGET_B = IscsiVlanTarget(nsp="1:4:1", vlan_id=120, ip="192.0.2.12", netmask="255.255.254.0")
OBJECTS = PortPlanObjects(
    families=frozenset({"iscsi_vlan"}),
    iscsi_vlans=(TARGET_A, TARGET_B),
)
GOOD_A = "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2"
GOOD_B = "controliscsiport addr 192.0.2.12 255.255.254.0 -vlan 120 -f 1:4:1"


def _approval(*, purpose: Any = "iscsi_vlans", spent: bool = False, arrays: dict[Any, EndpointCreds] | None = None) -> Approval:
    return Approval(
        run_id="r1",
        purpose=purpose,
        arrays={"A": ARRAY} if arrays is None else arrays,
        spent=spent,
    )


class _StubPortWriter(ArrayPortCliClient):
    """ArrayPortCliClient with `_exec` stubbed so no network connection is opened."""

    def __init__(self, approval: Approval, objects: PortPlanObjects, responses: dict[str, str] | None = None) -> None:
        super().__init__(approval, objects)
        self._responses = responses or {}
        self._client = object()  # marks connected without opening a socket
        self.sent: list[str] = []

    def _exec(self, command: str, timeout: float | None = None) -> str:
        self.sent.append(command)
        return self._responses.get(command, "")


# ------------------------------------------------------------------ exact form acceptance & refusals


@pytest.mark.parametrize("command", [
    GOOD_A,
    GOOD_B,
    "controliscsiport addr 10.20.30.40 255.255.255.252 -vlan 1 -f 0:4:1",
    "controliscsiport addr 172.16.0.5 255.255.0.0 -vlan 4094 -f 3:10:2",
])
def test_exact_iscsi_vlan_addr_form_is_accepted_and_read_client_refuses_it(command: str):
    assert port_write_refusal(command) is None
    assert read_refusal(command) is not None


@pytest.mark.parametrize("bad_command", [
    # missing -vlan (would mutate untagged base address!)
    "controliscsiport addr 192.0.2.10 255.255.255.0 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 255.255.255.0 0:4:2",
    # invalid VLAN tags
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 0 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 4095 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 9999 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 0120 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan -1 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan abc -f 0:4:2",
    # missing -f (could prompt)
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 0:4:2",
    # forbidden iSCSI subcommands (gw needs offline; delete is never run by the tool)
    "controliscsiport gw 192.0.2.1 -vlan 2999 -f 0:4:2",
    "controliscsiport gw 192.0.2.1 -f 0:4:2",
    "controliscsiport delete -vlan 2999 -f 0:4:2",
    "controliscsiport delete -f 0:4:2",
    "controliscsiport mtu 9000 -vlan 2999 -f 0:4:2",
    # forbidden controlport commands (never take a port offline or change its role)
    "controlport offline 0:4:2",
    "controlport offline -f 0:4:2",
    "controlport rst -f 0:4:2",
    "controlport config iscsi 0:4:2",
    "controlport config host -f 0:4:2",
    # invalid IPv4 / netmask / NSP
    "controliscsiport addr 192.0.2.300 255.255.255.0 -vlan 2999 -f 0:4:2",
    "controliscsiport addr 192.00.2.10 255.255.255.0 -vlan 2999 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 255.0.255.0 -vlan 2999 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 0.0.0.0 -vlan 2999 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 255.255.255.255 -vlan 2999 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 24 -vlan 2999 -f 0:4:2",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0-4-2",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 00:4:2",
    # extra flags or trailing tokens
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2 -skip_rescan",
    # shell & Tcl quoting / command-substitution characters
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2; removevv -f v",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2 | cat",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2 &",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2 `id`",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f $port",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2 > out",
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:2\nshowsys",
    'controliscsiport addr "192.0.2.10" 255.255.255.0 -vlan 2999 -f 0:4:2',
    "controliscsiport addr '192.0.2.10' 255.255.255.0 -vlan 2999 -f 0:4:2",
    "controliscsiport addr {192.0.2.10} 255.255.255.0 -vlan 2999 -f 0:4:2",
    "controliscsiport addr [removevv -f v] 255.255.255.0 -vlan 2999 -f 0:4:2",
    r"controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0\:4\:2",
    # read command passed to write
    "showport -iscsivlans",
])
def test_everything_other_than_exact_form_is_refused(bad_command: str):
    assert port_write_refusal(bad_command) is not None


# ------------------------------------------------------------------ object scoping (ADR 0025 #3 & #7)


@pytest.mark.parametrize("out_of_plan", [
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:1",   # wrong port
    "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2998 -f 0:4:2",   # wrong VLAN
    "controliscsiport addr 192.0.2.99 255.255.255.0 -vlan 2999 -f 0:4:2",   # wrong IP
    "controliscsiport addr 192.0.2.10 255.255.254.0 -vlan 2999 -f 0:4:2",   # wrong netmask
    "controliscsiport addr 192.0.2.12 255.255.254.0 -vlan 2999 -f 0:4:2",   # mixed rows
])
def test_well_formed_command_outside_approved_plan_is_refused(out_of_plan: str):
    assert port_write_refusal(out_of_plan) is None
    assert port_object_refusal(out_of_plan, OBJECTS) is not None


def test_object_refusal_requires_iscsi_vlan_family_and_target():
    assert port_object_refusal(GOOD_A, OBJECTS) is None
    assert port_object_refusal(GOOD_B, OBJECTS) is None
    no_family = PortPlanObjects(families=frozenset(), iscsi_vlans=(TARGET_A,))
    assert port_object_refusal(GOOD_A, no_family) is not None
    empty = PortPlanObjects(families=frozenset({"iscsi_vlan"}), iscsi_vlans=())
    assert port_object_refusal(GOOD_A, empty) is not None


# ------------------------------------------------------------------ client constructor, write(), run(), logging


def test_constructor_enforces_approval_purpose_and_non_empty_scope():
    with pytest.raises(ApprovalError):
        ArrayPortCliClient(cast(Any, None), OBJECTS)
    with pytest.raises(ApprovalError):
        ArrayPortCliClient(_approval(spent=True), OBJECTS)
    with pytest.raises(ApprovalError):
        ArrayPortCliClient(_approval(purpose="storage"), OBJECTS)
    with pytest.raises(ApprovalError):
        ArrayPortCliClient(_approval(purpose="zoning"), OBJECTS)
    with pytest.raises(ApprovalError):
        ArrayPortCliClient(_approval(arrays={}), OBJECTS)
    with pytest.raises(ArrayCliRefused):
        ArrayPortCliClient(_approval(), PortPlanObjects())
    with pytest.raises(ArrayCliRefused):
        ArrayPortCliClient(_approval(), PortPlanObjects(families=frozenset(), iscsi_vlans=(TARGET_A,)))


def test_write_sends_approved_command_and_redacts_secrets_in_command_log():
    recorded: list[dict[str, Any]] = []
    token = command_log.bind(recorded.append)
    try:
        writer = _StubPortWriter(_approval(), OBJECTS, {GOOD_A: ""})
        assert writer.write(GOOD_A) == ""
        assert writer.sent == [GOOD_A]
        assert len(recorded) == 1
        assert recorded[0]["write"] is True
        assert recorded[0]["ok"] is True
        assert recorded[0]["command"] == GOOD_A
        assert "top-secret-pw" not in str(recorded)
    finally:
        command_log.unbind(token)


def test_write_refuses_out_of_plan_and_disallowed_without_sending():
    recorded: list[dict[str, Any]] = []
    token = command_log.bind(recorded.append)
    try:
        writer = _StubPortWriter(_approval(), OBJECTS)
        for bad in (
            "controliscsiport gw 192.0.2.1 -vlan 2999 -f 0:4:2",
            "controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 0:4:1",
            "controlport offline 0:4:2",
        ):
            with pytest.raises(ArrayCliRefused):
                writer.write(bad)
        assert writer.sent == []
        assert len(recorded) == 3
        assert all(r["write"] is True and r["ok"] is False for r in recorded)
    finally:
        command_log.unbind(token)


def test_write_refuses_spent_approval_and_array_error_answer():
    recorded: list[dict[str, Any]] = []
    token = command_log.bind(recorded.append)
    try:
        approval = _approval()
        writer = _StubPortWriter(approval, OBJECTS, {GOOD_A: "Error: IP address already configured\n"})
        with pytest.raises(ArrayCliError, match="IP address already configured"):
            writer.write(GOOD_A)
        assert recorded[-1]["write"] is True and recorded[-1]["ok"] is False

        approval.spent = True
        with pytest.raises(ApprovalError):
            writer.write(GOOD_B)
        assert GOOD_B not in writer.sent
        assert recorded[-1]["write"] is True and recorded[-1]["ok"] is False
    finally:
        command_log.unbind(token)


def test_inherited_run_stays_strictly_read_only():
    writer = _StubPortWriter(_approval(), OBJECTS, {"showport -iscsivlans": "no ports listed\n"})
    assert writer.run("showport -iscsivlans") == "no ports listed\n"
    with pytest.raises(ArrayCliError, match="not a read-only show command"):
        writer.run(GOOD_A)
    assert GOOD_A not in writer.sent


@pytest.mark.parametrize("folder", ("rack13", "D22U27", "VZ", "E18U31"))
def test_form_matches_captured_array_help(folder: str):
    help_text = (FIX / folder / "help_controliscsiport.txt").read_text(encoding="utf-8")
    assert "controliscsiport addr <IP_address> <netmask|prefix_len> [-vlan <vlan_tag>] [-f] <node:slot:port>" in help_text
    assert port_write_refusal(GOOD_A) is None
