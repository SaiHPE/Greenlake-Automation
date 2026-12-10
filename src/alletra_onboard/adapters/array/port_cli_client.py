"""Write-scoped SSH client for array port changes (ADR 0017 amended 2026-11-17, ADR 0025).

The read-only `ArrayCliClient` (`adapters/array/cli_client.py`) stays strictly read-only. This
separate subclass is ADR 0025 condition 7's single array-port write client, scoped by both form
family (`PortPlanObjects.families`) and exact approved target rows (`PortPlanObjects.iscsi_vlans`).

Today it carries exactly ONE form, for iSCSI VLANs (ADR 0017 amended 2026-11-17, pinned to
`help controliscsiport` on OS 10.5.0, 10.5.51, 10.5.60 and 10.6.0, `tests/fixtures/iscsi_vlan/`):

    controliscsiport addr <ipv4> <netmask> -vlan <1..4094> -f <n:s:p>

Everything else is refused: missing `-vlan`, tag outside 1..4094, missing `-f`, `controliscsiport gw`
(needs the port offline; stays in the separate change-window command set), `controliscsiport delete`,
`controlport offline` / `rst` / `config`, shell or Tcl quoting characters, and any port, VLAN, IP or
netmask not in the approved plan. Inherited `run()` keeps the read allowlist so read-back runs over
the same SSH session.
"""

from __future__ import annotations

import ipaddress
import re
import time
from typing import Any

from alletra_onboard.adapters import command_log
from alletra_onboard.adapters.array.cli_client import _FORBIDDEN_CHARS, ArrayCliClient
from alletra_onboard.domain.approval import Approval, require_approval
from alletra_onboard.domain.array_parse import answered_error
from alletra_onboard.domain.errors import ArrayCliError, ArrayCliRefused
from alletra_onboard.domain.plan_objects import IscsiVlanTarget, PortPlanObjects

_ISCSI_VLAN_ADDR = re.compile(
    r"^controliscsiport addr (?P<ip>\d{1,3}(?:\.\d{1,3}){3}) "
    r"(?P<mask>\d{1,3}(?:\.\d{1,3}){3}) -vlan (?P<vlan>\d{1,4}) -f (?P<nsp>\d+:\d+:\d+)$"
)

PORT_WRITE_FORMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("iscsi_vlan_addr", _ISCSI_VLAN_ADDR),
)

FORM_TEXT = "controliscsiport addr <ipv4> <netmask> -vlan <1..4094> -f <n:s:p>"
UNBOUND = "refused: this client was not built from an approved array-port plan, so it writes nothing"


def _valid_ipv4(text: str) -> bool:
    try:
        return str(ipaddress.IPv4Address(text)) == text
    except ValueError:
        return False


def _valid_netmask(text: str) -> bool:
    """Contiguous dotted IPv4 netmask with prefix length 1..31."""
    if not _valid_ipv4(text):
        return False
    bits = int(ipaddress.IPv4Address(text))
    if bits == 0 or (bits | (bits - 1)) & 0xFFFFFFFF != 0xFFFFFFFF:
        return False
    try:
        net = ipaddress.IPv4Network(f"0.0.0.0/{text}", strict=True)
    except ValueError:
        return False
    return str(net.netmask) == text and 1 <= net.prefixlen <= 31


def _valid_nsp(nsp: str) -> bool:
    return all(part == str(int(part)) for part in nsp.split(":"))


def port_write_refusal(command: str) -> str | None:
    """Why `ArrayPortCliClient.write` refuses the shape of `command`, or None when it matches the one form."""
    if any(ch in command for ch in _FORBIDDEN_CHARS):
        return "refused: command contains a forbidden shell or Tcl character"
    m = _ISCSI_VLAN_ADDR.match(command)
    if m is None:
        return f"refused: only '{FORM_TEXT}' may run here"
    ip, mask, vlan_str, nsp = m.group("ip"), m.group("mask"), m.group("vlan"), m.group("nsp")
    if not _valid_ipv4(ip):
        return f"refused: '{ip}' is not a valid IPv4 address"
    if not _valid_netmask(mask):
        return f"refused: '{mask}' is not a valid contiguous IPv4 netmask"
    vlan_id = int(vlan_str)
    if vlan_str != str(vlan_id) or not 1 <= vlan_id <= 4094:
        return f"refused: VLAN tag '{vlan_str}' must be a whole number from 1 to 4094"
    if not _valid_nsp(nsp):
        return f"refused: '{nsp}' is not a canonical N:S:P port"
    return None


def port_object_refusal(command: str, objects: PortPlanObjects) -> str | None:
    """Why `ArrayPortCliClient.write` refuses a well-formed `command` outside `objects`, or None when allowed."""
    if why := port_write_refusal(command):
        return why
    if "iscsi_vlan" not in objects.families:
        return "refused: this client is not authorised for the iscsi_vlan form family"
    m = _ISCSI_VLAN_ADDR.match(command)
    if m is None:
        return f"refused: only '{FORM_TEXT}' may run here"
    target = IscsiVlanTarget(
        nsp=m.group("nsp"),
        vlan_id=int(m.group("vlan")),
        ip=m.group("ip"),
        netmask=m.group("mask"),
    )
    if target not in objects.iscsi_vlans:
        return (
            f"refused: iSCSI VLAN {target.nsp} VLAN {target.vlan_id} "
            f"({target.ip} {target.netmask}) is not in the approved plan"
        )
    return None


class ArrayPortCliClient(ArrayCliClient):
    """Reads like `ArrayCliClient`; writes only the approved array-port forms on the plan's objects."""

    def __init__(
        self,
        approval: Approval,
        objects: PortPlanObjects,
        **kwargs: Any,
    ) -> None:
        live = require_approval(approval)
        creds = live.creds_for("iscsi_vlans", "A")
        if "iscsi_vlan" not in objects.families or not objects.iscsi_vlans:
            raise ArrayCliRefused(UNBOUND)
        super().__init__(creds.host, creds.username, creds.password.get_secret_value(), **kwargs)
        self._approval = live
        self._objects = objects

    @property
    def objects(self) -> PortPlanObjects:
        return self._objects

    def write_refusal(self, command: str) -> str | None:
        """Why `write` refuses `command` on this client, or None when it may run."""
        return port_write_refusal(command) or port_object_refusal(command, self._objects)

    def write(self, command: str, timeout: float | None = None) -> str:
        started = time.monotonic()
        if self._approval.spent:
            why = "refused: this approval has already been used"
            command_log.record(
                target=self.host, transport="ssh", command=command, started=started, ok=False,
                result=why, secrets=[self.password], write=True,
            )
            self._approval.require_live()
        if why := self.write_refusal(command):
            command_log.record(
                target=self.host, transport="ssh", command=command, started=started, ok=False,
                result=why, secrets=[self.password], write=True,
            )
            raise ArrayCliRefused(why)
        try:
            text = self._exec(command, timeout)
        except ArrayCliError as exc:
            command_log.record(
                target=self.host, transport="ssh", command=command, started=started, ok=False,
                result=str(exc), secrets=[self.password], write=True,
            )
            raise
        failed = answered_error(text)
        first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        command_log.record(
            target=self.host, transport="ssh", command=command, started=started, ok=not failed,
            result=first if failed else (first or "ok"), output=text,
            secrets=[self.password], write=True,
        )
        if failed:
            raise ArrayCliError(f"'{command}' failed on {self.host}: {first}")
        return text

    def __enter__(self) -> ArrayPortCliClient:
        self.connect()
        return self
