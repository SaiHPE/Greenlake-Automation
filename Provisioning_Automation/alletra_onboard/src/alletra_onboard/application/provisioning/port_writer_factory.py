"""Array-port SSH writer factory (STANDARD S2, S3, ADR 0017, ADR 0025): only provisioning.iscsi_vlan_apply may import this."""

from __future__ import annotations

from typing import TYPE_CHECKING

from alletra_onboard.adapters.array import port_cli_client as _port_cli_client
from alletra_onboard.domain.approval import Approval, require_approval
from alletra_onboard.domain.plan_objects import PortPlanObjects

if TYPE_CHECKING:
    from alletra_onboard.adapters.array.port_cli_client import ArrayPortCliClient


def make_port_writer(
    approval: Approval,
    objects: PortPlanObjects,
) -> ArrayPortCliClient:
    live = require_approval(approval)
    return _port_cli_client.ArrayPortCliClient(live, objects)


__all__ = ["make_port_writer"]
