# BL-67 per-stage as-built: live check on rack13

- Run ID: 697407c1-6ad3-43fb-8233-18d3adb4c126 (Provision only, rack13 array CZ2D2K014S, ESXi host 10.132.30.136)
- `lab/ui_live_lab.py`: 23 PASS, 0 FAIL
- `lab/init_walk_lab.py`: full profile with restart 112/0, init-only profile with restart 62/0
- Documents made: discovery_zoning, provisioning, full (all downloaded with HTTP 200); initialisation returns 404 for this mode, as the registry says

## Hand check against raw reads taken the same day (read-only SSH)

| Check | Raw source | Result |
|---|---|---|
| Fabric A port map rows | SW-F1 `switchshow` and `nsshow` | PASS: ports 0 (0:3:4), 1 (1:3:3), 3 (host .136 HBA ...12:a9). NPIV shadows 010001 and 010101 not counted |
| Fabric B port map rows | SW-F2 `switchshow` and `nsshow` | PASS: ports 1 (0:3:3), 9 (host .136 HBA ...12:a8), 17 (1:3:4) |
| No foreign WWPN | both switches | PASS: logins of hosts outside the run (F1 ports 9, 11; F2 ports 0, 3, 11) are not listed |
| Switch hardware table | `chassisshow`, `firmwareshow` | PASS: serials CZC50825RA and CZC50825RG, FOS v9.2.0b1 |
| Hosts and array ports seen | array `showhost -d` | PASS: 10005CED8C5312A9 on 1:3:3 and 0:3:4, as the array prints it (unclaimed `-- --` login) |
| Observation wording | array `showhost -d` | Fixed: ".136 reaches Fabric A only" was wrong because the host is logged in to SW-F2 port 9. It now reads "logs in to the array on Fabric A only" |
| Volume presentation | array `showvlun -t` | PASS: all 12 rows match (LUN, volume, host set) |

## Not covered

- Windows host 10.132.30.137 is not defined on the rack13 array (not in `showhost -d`), so it adds no rows to any array-based table. A run with an FC or iSCSI Windows host is still owed.
