# Live validation: BL-25 opt-in iSCSI VLAN direct apply (rack13 port `1:4:2`)

**Date:** 2026-11-30 · **Branch:** `feat/bl-25-iscsi-vlan-apply` · **ADR:** [ADR 0017](../adr/0017-iscsi-vlan-write-plane.md) · **Spec:** [SPEC-024](../specs/SPEC-024-iscsi-vlans.md)

## Target hardware & scope

- **Array:** `CZ2D2K014S` (`rack13-ARCUS`, `10.132.30.121`, HPE Alletra Storage MP B10230, OS `10.6.0`)
- **Test port:** `1:4:2` — free iSCSI port with no untagged base address (`0.0.0.0`, `VLANs=0`) and zero active iSCSI sessions (`0:4:1` and `1:4:1` carried live VME + ESXi sessions and were left untouched).
- **Scope note:** This live check covers a port with no untagged address and zero sessions (`1:4:2`). Adding a tagged VLAN on a port that already carries an untagged address and active sessions remains owed per ADR 0017 point 5.

## Driver and evidence

- **Script:** `lab/iscsi_vlan_apply_lab.py` (`ISCSI_PORT=1:4:2`) against the local app API (`http://127.0.0.1:8798`), plus `lab/init_walk_lab.py` (with restart) on both `full` and `init-only` builds.
- **Evidence archive:** `~/Downloads/iscsi_vlan_apply.zip` (pre/post `showport -iscsivlans` and `showport -iscsi` captures, preview & apply events, command log, removal output, `report.txt`).

## Results

### 1. `lab/iscsi_vlan_apply_lab.py` (`23 pass, 0 fail`)

| Check | Result | Notes |
|---|---|---|
| Baseline check | PASS | `1:4:2` had no VLAN 2999, no untagged base address, and 0 sessions |
| Compose, upload, `PROVISION_ONLY` run, `ports/preview` | PASS | `ports.previewed` carried `plan_id`, exact single create `controliscsiport addr 192.0.2.10 255.255.255.0 -vlan 2999 -f 1:4:2`, and gateway `192.0.2.1` held in `gateway_window` |
| Wrong `approved_plan` refusal | PASS | `POST /runs/{id}/ports/iscsi/apply` returned HTTP `409` and sent 0 writes |
| Opt-in apply (`ArrayPortCliClient`) | PASS | `ports.iscsi.applied` succeeded; command log confirmed ONLY the single `addr -vlan 2999 -f 1:4:2` command ran (no `gw`, no `offline`, no `rst`) |
| Live read-back | PASS | `showport -iscsivlans` showed `1:4:2` VLAN 2999 `192.0.2.10 255.255.255.0` with no gateway (`mtu=1500`); untagged base addresses on `0:4:1`, `1:4:1`, `1:4:2` unchanged |
| Removal & baseline restoration | PASS | Run's generated `controliscsiport delete -vlan 2999 -f 1:4:2` restored `showport -iscsivlans`, untagged base addresses, and `showport -iscsi` `(ip, vlans)` columns to exact pre-test baseline |

### 2. Initialisation regression check (`lab/init_walk_lab.py`, with restart)

- **Full build:** `112 pass, 0 fail`
- **Init-only build:** `62 pass, 0 fail`
