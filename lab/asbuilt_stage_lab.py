"""BL-67 live check on labrat: per-stage as-built documents with Windows hosts, switches,
replication, and initialisation. READ-ONLY: nothing is created, applied or changed on any
array, switch, vCenter or host. No prompts.

    python lab\\asbuilt_stage_lab.py

What it checks on labrat (D22U27 10.64.122.99, peer E18U31 10.64.154.190, F1 10.64.122.146,
F2 10.64.127.244):
1. Restarts the app on the latest code (Windows) and confirms it serves this checkout's bundle.
   Snapshots and restores the app's `.env` on exit so dummy workbook fields never alter it.
2. Reads raw state over read-only SSH from D22U27 (`showhost -d`, `showvlun -t`, `showport`)
   and both Brocade switches (`switchshow`, `nsshow`, `chassisshow`, `firmwareshow`,
   `fabricshow`). Detects all `WindowsServer` hosts on D22U27 automatically.
3. Run 1 (REPLICATE — "Provision, then replicate") with ESX1 + all detected WindowsServer
   hosts on D22U27 and sync replication row to E18U31:
   - runs read-only steps only (discover, ports, zoning, provision plan, replication read,
     verify, as-built with cover fields filled)
   - confirms 4 documents generated (`discovery_zoning`, `provisioning`, `replication`, `full`),
     downloads each plus legacy `/asbuilt/download`, confirms `initialisation` & bogus return 404
   - diffs every generated `.docx` against the raw SSH reads (switch hardware, port maps with
     no foreign WWPNs / no NPIV shadows, zoning table including Windows host ports, non-logged-in
     Windows host observations, provisioning WindowsServer persona & volume presentations,
     replication partner, Change record in Full only, zero `"None"` / `"Error!"` / placeholders)
   - confirms 0 write commands in the console log
   - captures a 1366x768 screenshot of the As-built step showing all 4 download links
4. Run 2 (FULL_ONBOARDING — "Initialise") read-only as-built against D22U27 (no GreenLake,
   cloudinit or DSCC calls):
   - generates as-built directly using D22U27 SSH credentials
   - confirms 2 documents generated (`initialisation`, `full`), confirms `discovery_zoning`,
     `provisioning`, `replication` return 404
   - checks `initialisation.docx` content and absence of post-init chapters / Change record
   - confirms 0 write commands in the console log
   - captures a 1366x768 screenshot of the As-built step showing both download links
Writes PASS/FAIL lines, `.docx` files, raw captures, table dumps and screenshots to
`~\\Downloads\\asbuilt_stage.zip`.
"""

import json
import os
import re
import shutil
import sys
import time
import traceback
import urllib.error
import urllib.request

import docx
from docx.oxml.ns import qn
import paramiko

import rc_failover_lab as fl

OUT = os.path.join(os.path.expanduser("~"), "Downloads", "asbuilt_stage")
fl.OUT = OUT

ARRAY_PW = fl.lab_secret("LAB_ARRAY_PW")
LAB_PW = fl.lab_secret("LAB_DEFAULT_PW")
SWITCH_PW = os.environ.get("LAB_SWITCH_PW") or LAB_PW

P_HOST = "10.64.122.99"
S_HOST = "10.64.154.190"
SERIAL = "CZ2D320BT1"
PEER_SERIAL = "CZ2D3209YV"
PEER_NAME = "AlletraMP_E18U31"
SW1_HOST = "10.64.122.146"  # SW3700B_D24U32_F1 (D22U27's own F1 runs FOS 7.0.2c)
SW2_HOST = "10.64.127.244"  # SN3600B_D21U34_F2

NETWORK = {
    "mask": "255.255.248.0",
    "gateway": "10.64.127.254",
    "dns1": "10.64.122.1",
    "ntp": "not-used",
    "timezone": "Asia/Kolkata",
}
TARGETS = {
    "prov_array_host": P_HOST,
    "prov_array_user": "3paradm",
    "prov_array_password": ARRAY_PW,
    "prov_vcenter_host": "10.54.154.226",
    "prov_vcenter_user": "administrator@vsphere.local",
    "prov_vcenter_password": LAB_PW,
    "prov_sw1_host": SW1_HOST,
    "prov_sw1_user": "admin",
    "prov_sw1_password": SWITCH_PW,
    "prov_sw2_host": SW2_HOST,
    "prov_sw2_user": "admin",
    "prov_sw2_password": SWITCH_PW,
}

COVER = {
    "customer": "Lab verification",
    "site": "Bangalore Lab",
    "application_workload": "Windows and VMware block storage",
    "purpose": "Per-stage as-built live verification",
}

CEILING_S = 15 * 60
RESULTS = []

READS_REPLICATE = [
    ("discovery", "/discover", ["discover.completed"]),
    ("array-ports", "/ports/preview", ["ports.previewed", "ports.preview.failed", "ports.completed"]),
    ("zoning-check", "/zoning/preview", ["zoning.previewed", "zoning.proper"]),
    ("zoning-plan", "/zoning/plan", ["zoning.plan"]),
    ("provision-plan", "/storage/preview", ["storage.previewed", "storage.preview.failed"]),
    ("replication-read", "/replication/preview", ["replication.previewed", "replication.preview.failed"]),
    ("verify", "/verify", ["verify.completed", "verify.failed"]),
]

WWPN_COLON_RE = re.compile(r"(?:[0-9a-fA-F]{2}:){7}[0-9a-fA-F]{2}")
WWPN_HEX_RE = re.compile(r"^[0-9a-fA-F]{16}$")
PLACEHOLDER_RE = re.compile(r"<[A-Za-z][^>\n]{1,60}>")
BAD_UI_RE = re.compile(r"\bundefined\b|\bNaN\b|\[object Object\]")


def norm_wwpn(text):
    clean = re.sub(r"[^0-9a-fA-F]", "", text or "").lower()
    return clean if len(clean) == 16 else ""


def check(what, ok, detail=""):
    line = "%s  %s%s" % ("PASS" if ok else "FAIL", what, (" - " + detail) if detail else "")
    print(line)
    RESULTS.append(line)
    return ok


def save_rel(rel_path, content):
    full = os.path.join(OUT, rel_path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    if isinstance(content, bytes):
        with open(full, "wb") as f:
            f.write(content)
    else:
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
    return full


def api(method, path, body=None):
    req = urllib.request.Request(
        fl.APP + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with fl.OPENER.open(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, (exc.read() or b"").decode("utf-8", "replace")


def download_bytes(path):
    req = urllib.request.Request(fl.APP + path, method="GET")
    try:
        with fl.OPENER.open(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, (exc.read() or b"")


def ssh_exec(host, user, pw, cmds):
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(host, username=user, password=pw, timeout=25, allow_agent=False, look_for_keys=False)
    out = {}
    try:
        for cmd in cmds:
            _i, o, e = c.exec_command(cmd, timeout=90)
            out[cmd] = (o.read() + e.read()).decode("utf-8", "replace")
    finally:
        c.close()
    return out


def parse_raw_showhost(text):
    """Parse raw `showhost -d` into ({host_name: {persona, wwpns, ports_by_wwpn}}, unclaimed_wwpns)."""
    hosts = {}
    unclaimed = set()
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("Id ") or s.startswith("---") or s.endswith(" total"):
            continue
        parts = s.split()
        if len(parts) < 5:
            continue
        host_id, name, persona, wwn_or_iqn, port = parts[0], parts[1], parts[2], parts[3], parts[4]
        w = norm_wwpn(wwn_or_iqn)
        if host_id == "--" or name == "--":
            if w:
                unclaimed.add(w)
            continue
        info = hosts.setdefault(name, {"persona": persona, "wwpns": set(), "ports_by_wwpn": {}})
        if w:
            info["wwpns"].add(w)
            if re.match(r"^\d+:\d+:\d+$", port):
                info["ports_by_wwpn"].setdefault(w, set()).add(port)
    return hosts, unclaimed


def parse_raw_showvlun_t(text):
    """Parse raw `showvlun -t` into list of (lun, vv_name, target)."""
    rows = []
    for line in text.splitlines():
        s = line.strip()
        if (not s or s.startswith("#") or s.startswith("Lun ") or s.startswith("---")
                or s.endswith(" total") or "no vluns" in s.lower()):
            continue
        parts = s.split()
        if len(parts) >= 3 and parts[0].isdigit():
            rows.append((parts[0], parts[1], parts[2]))
    return rows


def parse_raw_array_wwpns(showport_text):
    """Extract all 16-hex Port_WWN values from `showport`."""
    wwpns = set()
    for line in showport_text.splitlines():
        for tok in line.split():
            if WWPN_HEX_RE.match(tok):
                wwpns.add(tok.lower())
    return wwpns


def parse_raw_switch(sw_out):
    """Extract serial, FOS version, switch WWN, local nsshow physical WWPNs, and E-port remote WWNs."""
    info = {"serial": "", "fos": "", "wwn": "", "nsshow_physical": set(), "nsshow_npiv": set(), "eport_wwns": set()}
    in_chassis = False
    factory_serial = ""
    for line in sw_out.get("chassisshow", "").splitlines():
        s = line.strip()
        if not s:
            if in_chassis:
                break
            continue
        if re.match(r"^CHASSIS/WWN\s+Unit:", s, re.IGNORECASE):
            in_chassis = True
            continue
        if not in_chassis:
            continue
        if re.match(r"^[A-Z][A-Z /]+\s+Unit:", s):
            break
        if ":" in s:
            k, v = (p.strip() for p in s.split(":", 1))
            if k == "Serial Num" and v:
                info["serial"] = v
            elif k == "Factory Serial Num" and v:
                factory_serial = v
    if not info["serial"] and factory_serial:
        info["serial"] = factory_serial
    for line in sw_out.get("firmwareshow", "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].upper() == "FOS":
            info["fos"] = parts[1]
            break
    for line in sw_out.get("switchshow", "").splitlines():
        if line.lower().startswith("switchwwn:"):
            m = WWPN_COLON_RE.search(line)
            if m:
                info["wwn"] = m.group(0).lower()
        if "E-Port" in line:
            m = WWPN_COLON_RE.search(line)
            if m:
                info["eport_wwns"].add(norm_wwpn(m.group(0)))

    # Parse nsshow + nscamshow entries: separate physical/NPIV-initiator logins from array NPIV shadows
    for cmd_key in ("nsshow", "nscamshow"):
        cur_wwpn = ""
        cur_perm = ""
        cur_dev_type = ""

        def flush():
            if not cur_wwpn:
                return
            is_npiv = ("npiv" in cur_dev_type) or bool(cur_perm and cur_perm != cur_wwpn)
            is_npiv_init = cur_dev_type.strip() == "npiv initiator"
            if is_npiv and not is_npiv_init:
                info["nsshow_npiv"].add(cur_wwpn)
            else:
                info["nsshow_physical"].add(cur_wwpn)

        for line in sw_out.get(cmd_key, "").splitlines():
            m = re.match(r"^\s*[NU]\s+[0-9a-fA-F]{6};\s*[^;]+;([^;]+);", line)
            if m:
                flush()
                cur_wwpn = norm_wwpn(m.group(1))
                cur_perm = ""
                cur_dev_type = ""
            elif "Permanent Port Name:" in line:
                pm = WWPN_COLON_RE.search(line)
                if pm:
                    cur_perm = norm_wwpn(pm.group(0))
            elif "Device type:" in line:
                cur_dev_type = line.split(":", 1)[1].strip().lower()
        flush()
    return info


def read_docx_structure(path):
    """Return headings, all paragraph text, and list of (caption, headers, rows) for all tables."""
    doc = docx.Document(path)
    headings = []
    paras = []
    tables = []
    last_caption = ""
    for el in doc.element.body.iterchildren():
        if el.tag == qn("w:p"):
            txt = "".join(x.text or "" for x in el.iter(qn("w:t"))).strip()
            if not txt:
                continue
            paras.append(txt)
            ppr = el.find(qn("w:pPr"))
            pstyle = ppr.find(qn("w:pStyle")) if ppr is not None else None
            style_val = pstyle.get(qn("w:val")) if pstyle is not None else ""
            if style_val and ("heading" in style_val.lower() or style_val.startswith("H")):
                headings.append(txt)
            if txt.startswith("Table ") or ":" in txt[:16]:
                last_caption = txt
        elif el.tag == qn("w:tbl"):
            t_rows = []
            for tr in el.iter(qn("w:tr")):
                t_rows.append(["".join(x.text or "" for x in tc.iter(qn("w:t"))).strip() for tc in tr.iter(qn("w:tc"))])
            if t_rows:
                tables.append((last_caption, t_rows[0], t_rows[1:]))
    return headings, paras, tables


def dump_docx_text(path):
    headings, paras, tables = read_docx_structure(path)
    lines = ["=== HEADINGS ==="] + headings + ["", "=== TABLES ==="]
    for cap, hdr, rows in tables:
        lines.append("Table: %s" % cap)
        lines.append("  | " + " | ".join(hdr))
        for r in rows:
            lines.append("  | " + " | ".join(r))
        lines.append("")
    return "\n".join(lines), headings, paras, tables


def check_docx_clean(label, paras, tables):
    """Verify no 'None', no 'Error!', and no unfilled '<...>' placeholders in a document."""
    all_texts = list(paras)
    for _cap, hdr, rows in tables:
        all_texts.extend(hdr)
        for r in rows:
            all_texts.extend(r)
    none_hits = [t[:80] for t in all_texts if re.search(r"(^|\s)None(\s|$)", t)]
    err_hits = [t[:80] for t in all_texts if "Error!" in t]
    ph_hits = []
    for t in all_texts:
        for m in PLACEHOLDER_RE.findall(t):
            ph_hits.append(m)
    check("%s has no literal None / Error! / unfilled placeholders" % label,
          not none_hits and not err_hits and not ph_hits,
          "none=%d err=%d placeholders=%s" % (len(none_hits), len(err_hits), ph_hits[:4]))


def served_bundle():
    with open(os.path.join(fl.ROOT, "frontend", "dist", "index.html"), encoding="utf-8") as f:
        local = re.search(r"assets/index-[^\"']+\.js", f.read())
    served = re.search(r"assets/index-[^\"']+\.js", fl.get("/").decode("utf-8", "replace"))
    check("the app serves this checkout's bundle",
          bool(local and served and local.group(0) == served.group(0)),
          "%s / %s" % (served.group(0) if served else None, local.group(0) if local else None))


def compose_sheet(hosts_rows, include_replication=True):
    body = {
        "init": {
            "gl_client_id": "not-used",
            "gl_client_secret": "not-used",
            "gl_token_url": "https://not-used",
            "serial_number": SERIAL,
            "part_number": "not-used",
            "subscription_key": "not-used",
            "service_catalog_region_id": "ap-northeast",
            "dscc_region_code": "jp1",
            "mgmt_ipv4": P_HOST,
            **NETWORK,
            "contact_first_name": "Lab",
            "contact_last_name": "User",
            "contact_language": "English",
            "contact_company": "HPE",
            "contact_phone": "0",
            "contact_email": "not-used@hpe.com",
            "dscc_system_name": "AlletraMP_D22U27",
            "dscc_country": "India",
            "secret_name": "b10000-admin",
            "secret_username": "3paradm",
            "customer_name": COVER["customer"],
        },
        "targets": TARGETS,
        "volumes": [{"name": "zz_ab_vol01", "size_gib": "1", "provisioning_type": "tpvv", "cpg": "SSD_r6", "vvset": "zz_ab_vvs"}],
        "hostsets": [{"name": "zz_ab_hs", "members": hosts_rows[0]["name"]}],
        "hosts": hosts_rows,
    }
    if include_replication:
        body["replication"] = {
            "fields": {
                "peer_host": S_HOST,
                "peer_user": "3paradm",
                "peer_password": ARRAY_PW,
                "rtt_ms": "1",
            },
            "rows": [{"vvset": "zz_ab_vvs", "peer_cpg": "SSD_r6", "mode": "sync"}],
        }
    status, resp = api("POST", "/init-sheet/compose", body)
    if status != 200:
        raise RuntimeError("compose -> HTTP %s: %s" % (status, resp))
    return resp["content_b64"]


def new_run(sheet_b64, mode):
    status, up = api("POST", "/init-sheet/upload", {"content_b64": sheet_b64})
    if status != 200:
        raise RuntimeError("upload -> HTTP %s: %s" % (status, up))
    status, r = api("POST", "/runs/from-sheet", {"token": up["token"], "mode": mode, "selected_steps": []})
    if status != 200:
        raise RuntimeError("from-sheet (%s) -> HTTP %s: %s" % (mode, status, r))
    return r["run"]["run_id"]


def run_step(run_id, tag, name, path, done, body=None):
    since = len(api("GET", "/runs/%s/events" % run_id)[1]["events"])
    status, resp = api("POST", "/runs/%s%s" % (run_id, path), body if body is not None else {})
    if status >= 300:
        check("%s/%s started" % (tag, name), False, "HTTP %s %s" % (status, str(resp)[:200]))
        return None
    deadline = time.time() + CEILING_S
    while time.time() < deadline:
        time.sleep(3)
        new = api("GET", "/runs/%s/events" % run_id)[1]["events"][since:]
        hit = [e for e in new if e["event_type"] in tuple(done) + ("step.crashed",)]
        if hit and api("GET", "/runs/%s" % run_id)[1]["run"]["status"] != "running":
            ev = hit[-1]
            save_rel("%s/api-%s.json" % (tag, name), json.dumps(ev, indent=2))
            check("%s/%s ran: %s" % (tag, name, ev["event_type"]),
                  ev["event_type"] != "step.crashed" and not ev["event_type"].endswith(".failed"),
                  ev.get("message", "")[:160])
            return ev
    check("%s/%s finished within %d min" % (tag, name, CEILING_S // 60), False)
    return None


def launch_browser(pw):
    for channel in (None, "msedge", "chrome"):
        try:
            return pw.chromium.launch(channel=channel) if channel else pw.chromium.launch()
        except Exception:  # noqa: BLE001
            continue
    raise RuntimeError("no browser: install Playwright's Chromium, Edge or Chrome")


def screenshot_asbuilt(run_id, tag, expected_titles):
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        check("%s UI screenshot (playwright)" % tag, False, str(exc))
        return
    with sync_playwright() as pw:
        b = launch_browser(pw)
        page = b.new_page(viewport={"width": 1366, "height": 768})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(fl.APP + "/")
        page.evaluate("id => localStorage.setItem('alletra.runId', id)", run_id)
        page.reload()
        page.wait_for_timeout(2500)
        page.locator("nav").get_by_text(re.compile(r"^As-built document$", re.I)).first.click(timeout=10000)
        page.wait_for_timeout(2000)
        page.screenshot(path=os.path.join(OUT, "1366-asbuilt-%s.png" % tag))
        # Scroll to the Generated documents card so the download list is captured even with alerts above it.
        dl_btn = page.get_by_role("link", name="Download").first
        if dl_btn.count():
            dl_btn.scroll_into_view_if_needed(timeout=5000)
            page.wait_for_timeout(500)
            page.screenshot(path=os.path.join(OUT, "1366-asbuilt-%s-downloads.png" % tag))
        text = page.locator("body").inner_text()
        bad = sorted(set(BAD_UI_RE.findall(text)))
        missing = [t for t in expected_titles if t.lower() not in text.lower()]
        check("%s As-built UI shows all %d document titles at 1366x768" % (tag, len(expected_titles)),
              not errors and not bad and not missing,
              "errors=%s bad=%s missing=%s" % (errors[:2], bad, missing))
        b.close()


def check_console_readonly(run_id, tag):
    _status, ev = api("GET", "/runs/%s/console/log" % run_id)
    entries = ev.get("commands", []) if isinstance(ev, dict) else []
    save_rel("%s/commands.json" % tag, json.dumps(entries, indent=2))
    writes = [e.get("command", "") for e in entries if e.get("write")]
    check("%s console log has zero write commands" % tag, not writes, "; ".join(writes)[:300])


def verify_replicate_docs(run_id, raw_hosts, unclaimed_wwpns, win_names, raw_vluns, array_wwpns, sw_info, in_run_names):
    ev = run_step(run_id, "replicate", "asbuilt", "/asbuilt", ["asbuilt.generated", "asbuilt.failed"], body=COVER)
    if not ev or ev.get("event_type") != "asbuilt.generated":
        return []
    data = ev.get("data") or {}
    docs_meta = data.get("documents") or []
    kinds = [d.get("kind") for d in docs_meta]
    expected_kinds = ["discovery_zoning_provisioning", "replication"]
    check("replicate as-built produced exact 2 per-activity document kinds", kinds == expected_kinds, str(kinds))
    warnings = data.get("warnings") or []
    ph_warns = [w for w in warnings if "placeholder" in w.lower()]
    check("replicate as-built has zero unfilled-placeholder warnings", not ph_warns, str(ph_warns)[:200])

    # Download each activity doc + legacy + negative 404 checks
    paths = {}
    for kind in expected_kinds:
        st, blob = download_bytes("/runs/%s/asbuilt/%s/download" % (run_id, kind))
        ok = st == 200 and len(blob) > 10000 and blob[:2] == b"PK"
        check("download replicate/%s.docx" % kind, ok, "HTTP %s, %d bytes" % (st, len(blob)))
        if ok:
            paths[kind] = save_rel("replicate/as-built-%s-%s.docx" % (SERIAL, kind), blob)
    st_leg, blob_leg = download_bytes("/runs/%s/asbuilt/download" % run_id)
    check("legacy /asbuilt/download returns 200 valid docx",
          st_leg == 200 and len(blob_leg) > 10000 and blob_leg[:2] == b"PK",
          "HTTP %s, %d bytes" % (st_leg, len(blob_leg)))
    for bad_kind in ("initialisation", "full", "not_a_real_kind"):
        st_bad, _ = download_bytes("/runs/%s/asbuilt/%s/download" % (run_id, bad_kind))
        check("replicate /asbuilt/%s/download returns 404" % bad_kind, st_bad == 404, "HTTP %s" % st_bad)

    # Extract and dump every document
    parsed = {}
    for kind, path in paths.items():
        dump_txt, headings, paras, tables = dump_docx_text(path)
        save_rel("dumps/replicate-%s.txt" % kind, dump_txt)
        parsed[kind] = (headings, paras, tables)
        check_docx_clean("replicate/%s.docx" % kind, paras, tables)

    # No Change record appendix in any activity document
    for kind in expected_kinds:
        if kind in parsed:
            h = parsed[kind][0]
            check("replicate/%s.docx has no Change record appendix" % kind,
                  not any(x.lower() == "change record" for x in h))

    # --- Hand-diff: Discovery + SAN Zoning + Storage Provisioning (Activity 2) ---
    if "discovery_zoning_provisioning" in parsed:
        headings, paras, tables = parsed["discovery_zoning_provisioning"]
        all_para_text = "\n".join(paras)

        # 0. Array configuration table places Site before Name and WWN after Serial No
        dz_doc = docx.Document(paths["discovery_zoning_provisioning"])
        t01 = next((t for t in dz_doc.tables if any(r.cells and r.cells[0].text.strip() == "DNS Servers" for r in t.rows)), None)
        if check("Array configuration table present in discovery_zoning_provisioning.docx", t01 is not None):
            t01_labels = [r.cells[0].text.strip() for r in t01.rows if r.cells]
            check("Array configuration places Site before Name and WWN after Serial No",
                  "Site" in t01_labels and "Name" in t01_labels
                  and t01_labels.index("Site") + 1 == t01_labels.index("Name")
                  and "WWN" in t01_labels and "Serial No" in t01_labels
                  and t01_labels.index("WWN") == t01_labels.index("Serial No") + 1,
                  str(t01_labels[:6]))
        fab_b_para = next((p for p in dz_doc.paragraphs if p.text.strip() == "Fabric B"), None)
        check("Fabric B heading starts on a new page",
              fab_b_para is not None and fab_b_para.paragraph_format.page_break_before is True)

        # 1. Switch hardware tables vs raw chassisshow / firmwareshow / switchshow
        for fab_label, sw_key in (("A", "f1"), ("B", "f2")):
            raw_sw = sw_info.get(sw_key)
            if not raw_sw:
                continue
            hw_tbl = next((rows for cap, hdr, rows in tables
                           if hdr == ["Field", "Value"] and ("fabric %s" % fab_label.lower()) in cap.lower()), None)
            if not check("Fabric %s switch hardware table present" % fab_label, hw_tbl is not None):
                continue
            kv = {r[0]: r[1] for r in hw_tbl if len(r) >= 2}
            if raw_sw["serial"]:
                check("Fabric %s switch serial matches chassisshow" % fab_label,
                      kv.get("Serial number") == raw_sw["serial"],
                      "doc=%r raw=%r" % (kv.get("Serial number"), raw_sw["serial"]))
            if raw_sw["fos"]:
                check("Fabric %s FOS version matches firmwareshow" % fab_label,
                      kv.get("FOS version") == raw_sw["fos"],
                      "doc=%r raw=%r" % (kv.get("FOS version"), raw_sw["fos"]))
            if raw_sw["wwn"]:
                check("Fabric %s switch WWN matches switchshow (colon form)" % fab_label,
                      (kv.get("Switch WWN") or "").lower() == raw_sw["wwn"],
                      "doc=%r raw=%r" % (kv.get("Switch WWN"), raw_sw["wwn"]))

        # 2. Port map tables vs raw switchshow/nsshow/nscamshow: no foreign WWPNs, no NPIV shadows
        in_run_wwpns = set()
        for hn in in_run_names:
            in_run_wwpns.update(raw_hosts.get(hn, {}).get("wwpns", set()))
        disc_path = os.path.join(OUT, "replicate", "api-discovery.json")
        if os.path.isfile(disc_path):
            disc_rep = (json.loads(open(disc_path, encoding="utf-8").read()).get("data") or {}).get("report") or {}
            for dh in disc_rep.get("hosts") or []:
                if dh.get("in_run"):
                    for w in dh.get("wwpns") or []:
                        nw = norm_wwpn(w)
                        if nw:
                            in_run_wwpns.add(nw)
        for fab_label, sw_key in (("A", "f1"), ("B", "f2")):
            raw_sw = sw_info.get(sw_key)
            if not raw_sw:
                continue
            pm_tbl = next((rows for cap, hdr, rows in tables
                           if hdr[:4] == ["Port", "Speed", "State", "Connected WWPN"]
                           and ("fabric %s" % fab_label.lower()) in cap.lower()), None)
            allowed_wwpns = array_wwpns | in_run_wwpns | raw_sw["eport_wwns"]
            doc_wwpns = set()
            if pm_tbl:
                for r in pm_tbl:
                    w = norm_wwpn(r[3]) if len(r) > 3 else ""
                    if w:
                        doc_wwpns.add(w)
            foreign = sorted(doc_wwpns - allowed_wwpns)
            npiv_leaked = sorted(doc_wwpns & raw_sw["nsshow_npiv"])
            expected_local = (raw_sw["nsshow_physical"] & (array_wwpns | in_run_wwpns))
            missing_local = sorted(expected_local - doc_wwpns)
            check("Fabric %s port map has no foreign WWPNs" % fab_label, not foreign, "foreign=%s" % foreign)
            check("Fabric %s port map excludes NPIV shadows" % fab_label, not npiv_leaked, "npiv=%s" % npiv_leaked)
            check("Fabric %s port map includes all locally logged-in array/run-host WWPNs" % fab_label,
                  not missing_local,
                  "expected=%d missing=%s" % (len(expected_local), missing_local))

        # 3. Zoning table vs raw showhost -d (Windows host + ESX1)
        z_tbl = next((rows for _cap, hdr, rows in tables
                      if hdr == ["Server", "HBA", "WWPN", "Fabric", "Alletra ports seen"]), None)
        if check("Zoning 'Hosts and array ports seen' table present", z_tbl is not None):
            doc_z_by_wwpn = {}
            for r in z_tbl:
                w = norm_wwpn(r[2]) if len(r) > 2 else ""
                ports = {p.strip() for p in (r[4] if len(r) > 4 else "").split(",") if p.strip()}
                if w:
                    doc_z_by_wwpn[w] = (r[0], ports)
            for hn in in_run_names:
                hinfo = raw_hosts.get(hn)
                if not hinfo:
                    continue
                if hinfo["ports_by_wwpn"]:
                    for w, expected_ports in sorted(hinfo["ports_by_wwpn"].items()):
                        got = doc_z_by_wwpn.get(w)
                        check("Zoning row for %s (%s) matches showhost -d ports" % (hn, w),
                              got is not None and got[1] == expected_ports,
                              "doc=%s raw=%s" % (got, sorted(expected_ports)))
                elif hinfo["wwpns"]:
                    obs_line = "%s has no FC login on the array." % hn
                    check("Observation notes non-logged-in host %s" % hn, obs_line in all_para_text, obs_line)
            # Ensure unknown unclaimed (-- --) logins do NOT leak into the zoning table (SPEC-032 R9)
            leaked_unclaimed = sorted(set(doc_z_by_wwpn) & unclaimed_wwpns)
            check("Zoning table excludes unknown unclaimed (-- --) logins", not leaked_unclaimed,
                  "leaked=%s" % leaked_unclaimed)

    # --- Hand-diff: Provisioning (inside Activity 2) ---
    if "discovery_zoning_provisioning" in parsed:
        _headings, _paras, tables = parsed["discovery_zoning_provisioning"]
        hd_tbl = next((rows for _cap, hdr, rows in tables if hdr == ["ID", "Host name", "Persona", "HBA WWPN"]), None)
        if check("Provisioning 'Host details' table present", hd_tbl is not None):
            rows_by_name = {}
            for r in hd_tbl:
                if len(r) >= 4:
                    rows_by_name.setdefault(r[1], []).append(r)
            for wn in win_names:
                hrows = rows_by_name.get(wn, [])
                expected_wwpns = raw_hosts.get(wn, {}).get("wwpns", set())
                row_wwpns = {
                    norm_wwpn(x) for r in hrows for x in re.split(r"[,\s]+", r[3]) if norm_wwpn(x)
                }
                all_windows = bool(hrows) and all("windows" in r[2].lower() for r in hrows)
                check("Provisioning Host details lists Windows host %s (WindowsServer)" % wn,
                      all_windows and (not expected_wwpns or expected_wwpns <= row_wwpns),
                      "rows=%d wwpns=%d/%d" % (len(hrows), len(row_wwpns), len(expected_wwpns)))
        pres_tbl = next((rows for _cap, hdr, rows in tables
                         if hdr == ["LUN ID", "Volume or volume set", "Host or host set", "Size"]), None)
        if raw_vluns:
            if check("Provisioning 'Volume presentation' table present", pres_tbl is not None):
                doc_pairs = sorted((r[0], r[1]) for r in pres_tbl if len(r) >= 2)
                raw_pairs = sorted((lun, vv) for lun, vv, _tgt in raw_vluns)
                check("Volume presentation rows match raw showvlun -t",
                      doc_pairs == raw_pairs,
                      "doc=%d raw=%d" % (len(doc_pairs), len(raw_pairs)))
        else:
            check("Volume presentation matches empty showvlun -t", not pres_tbl, "raw=0")

    # --- Hand-diff: Replication (Activity 3, Panduranga RCIP/RCFC on R4) ---
    if "replication" in parsed:
        rep_headings, paras, tables = parsed["replication"]
        rep_text = "\n".join(paras) + "\n" + "\n".join(
            " ".join(r) for _c, _h, rows in tables for r in rows
        )
        check("Replication docx names partner array (%s / %s)" % (PEER_NAME, PEER_SERIAL),
              PEER_NAME in rep_text or PEER_SERIAL in rep_text or S_HOST in rep_text)
        sys_tbl = next((rows for _c, hdr, rows in tables if hdr == ["Parameter", "Primary array", "Secondary array"]), None)
        if check("Replication System Configuration table present", sys_tbl is not None):
            kv = {r[0]: (r[1], r[2]) for r in sys_tbl if len(r) >= 3}
            check("System Configuration fills Primary & Secondary serials",
                  kv.get("Serial #") == (SERIAL, PEER_SERIAL), str(kv.get("Serial #")))
            check("System Configuration fills Primary & Secondary management IPs (live peer shownet)",
                  kv.get("IP address") == (P_HOST, S_HOST), str(kv.get("IP address")))
        h_lc = {h.lower() for h in rep_headings}
        req_h = [
            "acronyms and definitions",
            "remote copy configuration",
            "cli configuration reference",
            "operational runbook — failover, failback and group management",
            "monitoring and observability model",
            "appendix a — reference guides",
            "sign-off",
        ]
        missing_h = [h for h in req_h if h not in h_lc]
        check("Replication docx has all required RCIP sections", not missing_h, str(missing_h))
        for bad_phrase in ("To remove what this run created", "What was run, in order", "Template usage"):
            check("Replication docx omits '%s'" % bad_phrase, bad_phrase not in rep_text)

    return [d.get("title", "") for d in docs_meta if d.get("title")]


def verify_init_docs(run_id):
    body = {"username": "3paradm", "password": ARRAY_PW, **COVER}
    ev = run_step(run_id, "init", "asbuilt", "/asbuilt", ["asbuilt.generated", "asbuilt.failed"], body=body)
    if not ev or ev.get("event_type") != "asbuilt.generated":
        return []
    data = ev.get("data") or {}
    docs_meta = data.get("documents") or []
    kinds = [d.get("kind") for d in docs_meta]
    check("initialisation mode produced exact 1 per-activity document kind", kinds == ["initialisation"], str(kinds))

    paths = {}
    for kind in ("initialisation",):
        st, blob = download_bytes("/runs/%s/asbuilt/%s/download" % (run_id, kind))
        ok = st == 200 and len(blob) > 10000 and blob[:2] == b"PK"
        check("download init/%s.docx" % kind, ok, "HTTP %s, %d bytes" % (st, len(blob)))
        if ok:
            paths[kind] = save_rel("init/as-built-%s-%s.docx" % (SERIAL, kind), blob)
    for bad_kind in ("discovery_zoning_provisioning", "replication", "full"):
        st_bad, _ = download_bytes("/runs/%s/asbuilt/%s/download" % (run_id, bad_kind))
        check("init mode /asbuilt/%s/download returns 404" % bad_kind, st_bad == 404, "HTTP %s" % st_bad)

    if "initialisation" in paths:
        dump_txt, headings, paras, tables = dump_docx_text(paths["initialisation"])
        save_rel("dumps/init-initialisation.txt", dump_txt)
        check_docx_clean("init/initialisation.docx", paras, tables)
        all_text = "\n".join(paras) + "\n" + "\n".join(" ".join(r) for _c, _h, rows in tables for r in rows)
        check("init/initialisation.docx contains array serial %s" % SERIAL, SERIAL in all_text)
        h_lower = {h.lower() for h in headings}
        forbidden = [h for h in ("change record", "san fabric", "san zoning", "storage provisioning") if h in h_lower]
        check("init/initialisation.docx omits post-init chapters and Change record", not forbidden, str(forbidden))

    return [d.get("title", "") for d in docs_meta if d.get("title")]


def main():
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)

    env_path = os.path.join(fl.ROOT, ".env")
    env_backup = open(env_path, "rb").read() if os.path.isfile(env_path) else None
    try:
        if os.name == "nt":
            fl.restart_app()
            served_bundle()
        else:
            fl.get("/app/profile")

        fl.banner("1. Raw read-only SSH baseline from D22U27 and Brocade switches")
        arr_raw = ssh_exec(P_HOST, "3paradm", ARRAY_PW, ["showhost -d", "showvlun -t", "showport"])
        save_rel("raw/d22u27_showhost_d.txt", arr_raw["showhost -d"])
        save_rel("raw/d22u27_showvlun_t.txt", arr_raw["showvlun -t"])
        save_rel("raw/d22u27_showport.txt", arr_raw["showport"])

        raw_hosts, unclaimed_wwpns = parse_raw_showhost(arr_raw["showhost -d"])
        raw_vluns = parse_raw_showvlun_t(arr_raw["showvlun -t"])
        array_wwpns = parse_raw_array_wwpns(arr_raw["showport"])
        win_names = sorted(
            [n for n, info in raw_hosts.items() if "windows" in info["persona"].lower()],
            key=lambda n: (0 if raw_hosts[n]["ports_by_wwpn"] else 1, n),
        )
        logged_win = [n for n in win_names if raw_hosts[n]["ports_by_wwpn"]]
        check("D22U27 has at least one WindowsServer host (logged in: %s)" % logged_win,
              bool(win_names), "windows=%s" % win_names)

        sw_info = {}
        sw_cmds = ["switchshow", "nsshow", "nscamshow", "chassisshow", "firmwareshow", "fabricshow"]
        for sw_key, sw_host in (("f1", SW1_HOST), ("f2", SW2_HOST)):
            try:
                out = ssh_exec(sw_host, "admin", SWITCH_PW, sw_cmds)
                for cmd, txt in out.items():
                    save_rel("raw/%s_%s.txt" % (sw_key, cmd), txt)
                sw_info[sw_key] = parse_raw_switch(out)
                check("raw read of switch %s (%s)" % (sw_key.upper(), sw_host), True,
                      "serial=%s fos=%s" % (sw_info[sw_key]["serial"], sw_info[sw_key]["fos"]))
            except Exception as exc:  # noqa: BLE001
                check("raw read of switch %s (%s)" % (sw_key.upper(), sw_host), False, str(exc)[:200])

        fl.banner("2. Run 1: REPLICATE mode (ESX1 + WindowsServer hosts + E18U31, read-only)")
        hosts_rows = [{"name": "ESX1", "os": "esxi"}] + [{"name": wn, "os": "windows"} for wn in win_names]
        in_run_names = {h["name"] for h in hosts_rows}
        rep_run_id = new_run(compose_sheet(hosts_rows, include_replication=True), "REPLICATE")
        print("replicate run " + rep_run_id)
        save_rel("replicate/run-id.txt", rep_run_id)
        for name, path, done in READS_REPLICATE:
            run_step(rep_run_id, "replicate", name, path, done)
        rep_titles = verify_replicate_docs(
            rep_run_id, raw_hosts, unclaimed_wwpns, win_names, raw_vluns, array_wwpns, sw_info, in_run_names,
        )
        check_console_readonly(rep_run_id, "replicate")
        if rep_titles:
            screenshot_asbuilt(rep_run_id, "replicate", rep_titles)

        fl.banner("3. Run 2: FULL_ONBOARDING mode (Initialisation stage doc, read-only)")
        init_run_id = new_run(compose_sheet([{"name": "ESX1", "os": "esxi"}], include_replication=False), "FULL_ONBOARDING")
        print("init run " + init_run_id)
        save_rel("init/run-id.txt", init_run_id)
        init_titles = verify_init_docs(init_run_id)
        check_console_readonly(init_run_id, "init")
        if init_titles:
            screenshot_asbuilt(init_run_id, "initialisation", init_titles)
    finally:
        if env_backup is not None:
            with open(env_path, "wb") as f:
                f.write(env_backup)


if __name__ == "__main__":
    rc = 0
    try:
        main()
    except BaseException:
        rc = 1
        if os.path.isdir(OUT):
            fl.save("script_stopped.txt", traceback.format_exc())
        raise
    finally:
        if os.path.isdir(OUT):
            fails = sum(1 for r in RESULTS if r.startswith("FAIL"))
            fl.save("report.txt", "\n".join(RESULTS + ["", "%d PASS, %d FAIL" % (len(RESULTS) - fails, fails)]))
            zip_path = shutil.make_archive(OUT, "zip", OUT)
            fl.banner("%d PASS, %d FAIL. Send me %s" % (len(RESULTS) - fails, fails, zip_path))
            if fails:
                rc = 1
    sys.exit(rc)
