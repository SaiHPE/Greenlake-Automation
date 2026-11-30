"""BL-25 live check: opt-in iSCSI VLAN direct apply end-to-end against rack13-ARCUS. No prompts.

    UI_SHEET=<rack13_workbook.xlsx> python lab/iscsi_vlan_apply_lab.py

The app must be running on http://127.0.0.1:8765 (or LAB_APP).
CHANGES rack13-ARCUS port 0:4:2 by adding ONE safe documentation-range VLAN interface
(VLAN 2999, 192.0.2.10 / 255.255.255.0, optional gateway 192.0.2.1 left in the change-window set),
then removes it with the run's OWN generated removal command and verifies exact restoration:
1. Reads baseline `showport -iscsivlans` and `showport -iscsi` on the array and refuses to proceed
   if port 0:4:2 already carries VLAN 2999.
2. Composes a temporary sheet from UI_SHEET with one iSCSI network row:
   0:4:2 · VLAN 2999 · 192.0.2.10 · 255.255.255.0 · gateway 192.0.2.1
   (gateway included to verify it is NOT sent and remains in the separate change-window set).
3. Uploads the sheet, creates a PROVISION_ONLY run, runs `POST /runs/{id}/ports/preview`, and
   verifies `plan_id` is present, `cli` is the exact `addr ... -vlan 2999 -f 0:4:2` form, and
   the gateway is in `gateway_window`.
4. Verifies `POST /runs/{id}/ports/iscsi/apply` with a wrong `approved_plan` returns HTTP 409 and
   sends zero writes.
5. Calls `POST /runs/{id}/ports/iscsi/apply` with the real `plan_id`, waits for `ports.iscsi.applied`,
   and reads `showport -iscsivlans` + `showport -iscsi` live to confirm VLAN 2999 exists without
   a gateway and untagged base addresses on all ports match baseline.
6. In `finally`: ALWAYS executes the run's OWN generated removal line
   (`controliscsiport delete -vlan 2999 -f 0:4:2`) when VLAN 2999 is present and verifies
   `showport -iscsivlans` and `showport -iscsi` are back to exact baseline.
Evidence in ~/Downloads/iscsi_vlan_apply.zip.
"""

import base64
import json
import os
import re
import shutil
import sys
import time
import traceback
import urllib.error
import urllib.request

import paramiko

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rc_failover_lab as fl  # noqa: E402

from alletra_onboard.adapters.array.cli_client import ArrayCliClient
from alletra_onboard.application.platform import init_sheet
from alletra_onboard.application.provisioning.discovery import (
    parse_iscsi_untagged_ports,
    parse_iscsi_vlans,
    parse_showport_iscsi,
)
from alletra_onboard.application.provisioning.iscsi_network import untagged_addresses
from alletra_onboard.domain.models import RunMode

OUT = os.path.join(os.path.expanduser("~"), "Downloads", "iscsi_vlan_apply")
fl.OUT = OUT

SHEET = os.environ.get("UI_SHEET")
if not SHEET:
    sys.exit("UI_SHEET is not set. Point UI_SHEET to the rack13 initialisation workbook and run again.")

TEST_PORT = os.environ.get("ISCSI_PORT", "1:4:2")
TEST_VLAN = 2999
TEST_IP = "192.0.2.10"
TEST_MASK = "255.255.255.0"
TEST_GW = "192.0.2.1"
EXPECTED_ARRAYS = ("rack13-ARCUS", "CZ2D2K014S")
EXPECTED_ADDR = f"controliscsiport addr {TEST_IP} {TEST_MASK} -vlan {TEST_VLAN} -f {TEST_PORT}"
EXPECTED_GW = f"controliscsiport gw {TEST_GW} -vlan {TEST_VLAN} -f {TEST_PORT}"
EXPECTED_DELETE = f"controliscsiport delete -vlan {TEST_VLAN} -f {TEST_PORT}"
_DELETE_RE = re.compile(rf"^controliscsiport delete -vlan {TEST_VLAN} -f {re.escape(TEST_PORT)}$")

RESULTS = []


def check(what, ok, detail=""):
    line = "%s  %s%s" % ("PASS" if ok else "FAIL", what, (" - " + detail) if detail else "")
    print(line)
    RESULTS.append(line)
    return ok


def api(method, path, body=None):
    req = urllib.request.Request(
        fl.APP + path,
        method=method,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with fl.OPENER.open(req, timeout=180) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as exc:
        raw = (exc.read() or b"").decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw


def wait_for_event(run_id, wanted, after_count, timeout_s=180):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        _st, body = api("GET", f"/runs/{run_id}/events")
        evs = body.get("events", [])[after_count:]
        for ev in reversed(evs):
            if ev.get("event_type") in wanted:
                return ev, len(body.get("events", []))
        time.sleep(1.5)
    raise RuntimeError(f"timed out waiting for {wanted}")


def wait_run_not_running(run_id, timeout_s=90):
    """Wait until the app finishes any active background step (exceeding SSH exec timeout)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st, body = api("GET", f"/runs/{run_id}")
        status = (body.get("run") or {}).get("status") if isinstance(body, dict) else None
        if st != 200 or status != "running":
            return status
        time.sleep(1.0)
    return "running"


def read_array_iscsi(host, user, pw):
    with ArrayCliClient(host, user, pw) as cli:
        vlans_text = cli.run("showport -iscsivlans")
        iscsi_text = cli.run("showport -iscsi")
    vlans = parse_iscsi_vlans(vlans_text)
    raw_ports = parse_showport_iscsi(iscsi_text)
    raw_iscsi_cols = {p.nsp: (p.ip, p.vlans) for p in raw_ports}
    untagged = untagged_addresses(raw_ports, parse_iscsi_untagged_ports(vlans_text), vlans)
    untagged_map = {p.nsp: (p.ip, p.netmask, p.gateway) for p in untagged}
    return vlans_text, iscsi_text, vlans, untagged_map, raw_iscsi_cols


def run_removal_ssh(host, user, pw, command):
    if not _DELETE_RE.match(command):
        raise RuntimeError(f"refused unexpected removal command: {command}")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(host, username=user, password=pw, timeout=20, allow_agent=False, look_for_keys=False)
    try:
        _i, o, e = client.exec_command(command, timeout=60)
        out = (o.read() + e.read()).decode("utf-8", "replace")
        status = o.channel.recv_exit_status()
        return status, out
    finally:
        client.close()


def main():
    os.makedirs(OUT, exist_ok=True)
    raw_sheet = open(SHEET, "rb").read()
    parsed = init_sheet.parse_workbook_bytes(raw_sheet, mode=RunMode.PROVISION_ONLY)
    arr = parsed.provisioning_intent.array
    host = arr.host
    user = arr.username
    pw = arr.password.get_secret_value() or fl.lab_secret("LAB_ARRAY_PW")

    run_id = None
    created_by_us = False
    removal_cmd = EXPECTED_DELETE
    baseline_vlans = None
    baseline_untagged = None
    baseline_raw_iscsi = None

    try:
        # 1. Baseline read — refuse if VLAN 2999 already exists on 0:4:2
        vlans_text, iscsi_text, vlans, untagged, raw_iscsi = read_array_iscsi(host, user, pw)
        baseline_vlans = [(v.nsp, v.vlan_id, v.ip, v.netmask, v.gateway) for v in vlans]
        baseline_untagged = untagged
        baseline_raw_iscsi = raw_iscsi
        fl.save("01-baseline-iscsivlans.txt", vlans_text)
        fl.save("01-baseline-iscsi.txt", iscsi_text)
        present = [v for v in vlans if v.nsp == TEST_PORT and v.vlan_id == TEST_VLAN]
        if not check(f"baseline: {TEST_PORT} has no VLAN {TEST_VLAN}", not present, str(present)):
            sys.exit(1)

        # 2. Compose temporary sheet with one safe VLAN row + optional gateway
        st, comp = api("POST", "/init-sheet/compose", {
            "base_b64": base64.b64encode(raw_sheet).decode("ascii"),
            "iscsi_network": [{
                "port": TEST_PORT,
                "vlan": str(TEST_VLAN),
                "ip": TEST_IP,
                "netmask": TEST_MASK,
                "gateway": TEST_GW,
            }],
        })
        if not check("compose temporary sheet", st == 200 and bool(comp.get("content_b64")), f"HTTP {st}"):
            sys.exit(1)

        st, up = api("POST", "/init-sheet/upload", {"content_b64": comp["content_b64"]})
        if not check("upload composed sheet", st == 200 and bool(up.get("token")), f"HTTP {st}"):
            sys.exit(1)

        st, created = api("POST", "/runs/from-sheet", {"token": up["token"], "mode": "PROVISION_ONLY"})
        if not check("create PROVISION_ONLY run", st in (200, 201) and bool((created.get("run") or {}).get("run_id")), f"HTTP {st}"):
            sys.exit(1)
        run_id = created["run"]["run_id"]
        fl.save("02-run.json", json.dumps(created, indent=2))

        # 3. Preview ports
        _st, ev_before = api("GET", f"/runs/{run_id}/events")
        after_count = len(ev_before.get("events", []))
        st, _ = api("POST", f"/runs/{run_id}/ports/preview")
        if not check("start ports preview", st == 200, f"HTTP {st}"):
            sys.exit(1)
        ev, after_count = wait_for_event(
            run_id, {"ports.previewed", "ports.completed", "ports.preview.failed", "step.crashed"}, after_count,
        )
        fl.save("03-preview-event.json", json.dumps(ev, indent=2))
        iscsi_sec = (ev.get("data") or {}).get("iscsi") or {}
        plan = iscsi_sec.get("plan") or {}
        view = iscsi_sec.get("view") or {}
        plan_id = plan.get("plan_id") or ""
        actions = plan.get("actions") or []
        creates = [a for a in actions if a.get("state") == "create"]
        gw_lines = plan.get("gateway_window") or []

        # 3a. Target array & port safety guards — abort before writing if any fail
        ok_array = check(
            f"target array is rack13 ({'/'.join(EXPECTED_ARRAYS)})",
            plan.get("array") in EXPECTED_ARRAYS,
            str(plan.get("array")),
        )
        port_rows = [p for p in (view.get("iscsi_ports") or []) if p.get("nsp") == TEST_PORT]
        port_untagged = [p for p in port_rows if p.get("ip")]
        ok_untagged = check(
            f"{TEST_PORT} present in view with no untagged base address",
            len(port_rows) == 1 and not port_untagged,
            str(port_rows),
        )
        sessions_map = view.get("sessions")
        ok_sessions = check(
            f"{TEST_PORT} has zero iSCSI sessions",
            isinstance(sessions_map, dict) and sessions_map.get(TEST_PORT, 0) == 0,
            str(sessions_map.get(TEST_PORT, 0) if isinstance(sessions_map, dict) else "<missing>"),
        )

        # 3b. Plan shape guards — abort before writing if plan differs
        ok_plan_id = check("ports.previewed carries plan_id", ev.get("event_type") == "ports.previewed" and bool(plan_id), plan_id)
        ok_creates = check(
            "planned create actions are exactly [EXPECTED_ADDR]",
            len(actions) == 1 and [a.get("cli") for a in creates] == [EXPECTED_ADDR],
            str(actions),
        )
        ok_gw = check("gateway stays in change-window set", EXPECTED_GW in gw_lines, str(gw_lines))
        if not (ok_array and ok_untagged and ok_sessions and ok_plan_id and ok_creates and ok_gw):
            sys.exit(1)

        # Baseline proved VLAN 2999 absent and all guards passed; any VLAN 2999 seen from here on is ours.
        created_by_us = True

        # 4. Wrong approved_plan -> 409, zero writes
        st_bad, body_bad = api("POST", f"/runs/{run_id}/ports/iscsi/apply", {"approved_plan": "wrong-plan-id"})
        check("wrong approved_plan returns 409", st_bad == 409, f"HTTP {st_bad}: {body_bad}")
        _st_log, log_bad = api("GET", f"/runs/{run_id}/console/log")
        writes_before = [c for c in (log_bad.get("commands") or []) if c.get("write")]
        check("zero writes sent on rejected approval", len(writes_before) == 0, str(writes_before))

        # 5. Apply with real plan_id
        st_go, body_go = api("POST", f"/runs/{run_id}/ports/iscsi/apply", {"approved_plan": plan_id})
        if not check("start opt-in iSCSI VLAN apply", st_go == 200, f"HTTP {st_go}: {body_go}"):
            sys.exit(1)
        apply_ev, after_count = wait_for_event(
            run_id, {"ports.iscsi.applied", "ports.iscsi.apply.failed", "step.crashed"}, after_count,
        )
        fl.save("04-apply-event.json", json.dumps(apply_ev, indent=2))
        res = (apply_ev.get("data") or {}).get("result") or {}
        check("ports.iscsi.applied succeeded", apply_ev.get("event_type") == "ports.iscsi.applied" and not res.get("error"), str(res.get("error") or ""))
        removals = res.get("removals") or []
        check("run generated exact removal command", removals == [EXPECTED_DELETE], str(removals))
        if removals and _DELETE_RE.match(removals[0]):
            removal_cmd = removals[0]

        # 6. Live read-back verification
        after_vlans_text, after_iscsi_text, after_vlans, after_untagged, _after_raw = read_array_iscsi(host, user, pw)
        fl.save("05-after-apply-iscsivlans.txt", after_vlans_text)
        fl.save("05-after-apply-iscsi.txt", after_iscsi_text)
        found = [v for v in after_vlans if v.nsp == TEST_PORT and v.vlan_id == TEST_VLAN]
        check(
            "live showport -iscsivlans shows VLAN 2999 without gateway",
            len(found) == 1 and found[0].ip == TEST_IP and found[0].gateway == "",
            str(found),
        )
        check(
            "live untagged base addresses unchanged on all ports",
            after_untagged == baseline_untagged,
            f"before={baseline_untagged} after={after_untagged}",
        )
        _st_log2, log_after = api("GET", f"/runs/{run_id}/console/log")
        fl.save("06-command-log.json", json.dumps(log_after, indent=2))
        sent_writes = [c["command"] for c in (log_after.get("commands") or []) if c.get("write")]
        check("only exact addr command written (no gw, no offline)", sent_writes == [EXPECTED_ADDR], str(sent_writes))
    except Exception:
        fl.save("exception.txt", traceback.format_exc())
        check("unexpected exception", False, traceback.format_exc().splitlines()[-1])
    finally:
        if run_id:
            try:
                status = wait_run_not_running(run_id, timeout_s=135)
                if status == "running":
                    check("cleanup: app finished before removal", False, "run still running after 135 s; waiting extra 30 s")
                    wait_run_not_running(run_id, timeout_s=30)
            except Exception as exc:
                check("cleanup: wait for app to finish", False, str(exc))
        if created_by_us and baseline_vlans is not None:
            try:
                _vt, _it, cur_vlans, _cu, _cr = read_array_iscsi(host, user, pw)
                if any(v.nsp == TEST_PORT and v.vlan_id == TEST_VLAN for v in cur_vlans):
                    rc, out = run_removal_ssh(host, user, pw, removal_cmd)
                    fl.save("07-removal-output.txt", f"$ {removal_cmd}\nexit={rc}\n{out}")
                    check("cleanup: ran run's generated removal command", rc == 0 and "error" not in out.lower(), out.strip())
                final_vt, final_it, final_vlans, final_untagged, final_raw = read_array_iscsi(host, user, pw)
                fl.save("08-final-iscsivlans.txt", final_vt)
                fl.save("08-final-iscsi.txt", final_it)
                final_tuples = [(v.nsp, v.vlan_id, v.ip, v.netmask, v.gateway) for v in final_vlans]
                check("cleanup: showport -iscsivlans matches baseline", final_tuples == baseline_vlans, str(final_tuples))
                check("cleanup: untagged base addresses match baseline", final_untagged == baseline_untagged, str(final_untagged))
                check(
                    "cleanup: showport -iscsi address and vlans columns match baseline",
                    final_raw == baseline_raw_iscsi,
                    f"before={baseline_raw_iscsi} after={final_raw}",
                )
            except Exception as exc:
                check("cleanup failed", False, str(exc))
        fl.save("results.txt", "\n".join(RESULTS) + "\n")
        zip_path = shutil.make_archive(OUT, "zip", OUT)
        print(f"Evidence saved to {zip_path}")
        passed = sum(1 for r in RESULTS if r.startswith("PASS"))
        failed = sum(1 for r in RESULTS if r.startswith("FAIL"))
        print(f"{passed} pass, {failed} fail")
        sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
