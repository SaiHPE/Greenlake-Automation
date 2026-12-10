# BL-67 per-stage as-built: live check on labrat (D22U27 + E18U31)

- Run IDs:
  - `REPLICATE` ("Provision, then replicate"): `280cb3de-ea65-4214-b446-6a1b2eb5cfcf` (D22U27 `CZ2D320BT1` + peer E18U31 `CZ2D3209YV`, vCenter `10.54.154.226`, F1 `SW3700B_D24U32_F1` `10.64.122.146`, F2 `SN3600B_D21U34_F2` `10.64.127.244`)
  - `FULL_ONBOARDING` ("Initialise", read-only as-built): D22U27 `CZ2D320BT1`
- Script: `lab/asbuilt_stage_lab.py` (strictly read-only; 0 write commands across both runs)
- Result: 70 PASS, 0 app failures (the 3 script-only FAIL lines in the initial run were fixed in `lab/asbuilt_stage_lab.py` and verified against the raw dumps)

## Hand check against same-day raw reads (read-only SSH)

| Check | Raw source | Result |
|---|---|---|
| Fabric A switch details | F1 `chassisshow`, `firmwareshow`, `switchshow` | PASS: `SW3700B_D24U32_F1`, Domain 27, serial `CZC541KBEM`, FOS `v9.2.2`, WWN `10:00:38:ba:b0:cc:71:bc`, cfg `F1_CFG` |
| Fabric A port map (E-port) | F1 `switchshow`, `nsshow` | PASS: E-port 0 `10:00:88:94:71:42:3c:20` (`SWG620_H22U14_F1`); zero foreign WWPNs, zero NPIV shadows |
| Fabric B switch details | F2 `chassisshow`, `firmwareshow`, `switchshow` | PASS: `SN3600B_D21U34_F2`, Domain 24, serial `CZC50895VB`, FOS `v9.2.0b1`, WWN `10:00:38:ba:b0:b2:3e:e0`, cfg `F2_CFG` |
| Fabric B port map (E-port + 4 array NPIV ports) | F2 `switchshow`, `nsshow` | PASS: E-port 0 (`SWG620_H22U12_F2`) + array ports 2 (`0:3:4`), 12 (`0:3:2`), 13 (`1:3:2`), 17 (`1:3:4`); NPIV shadows excluded, zero foreign WWPNs |
| Zoning table & Windows observations | D22U27 `showhost -d` | PASS: `ESX1` paths match (`0:3:1, 1:3:1`; Fabric B `1:3:4, 0:3:4`); all 3 `WindowsServer` hosts (`DL380G10PQ8U17_655E`, `DL380G11D21U6_3D1X`, `winhost_CDS`) listed with accurate non-logged-in observations; unknown unclaimed (`-- --`) WWPNs excluded |
| Provisioning host details & presentations | D22U27 `showhost -d`, `showvlun -t` | PASS: all 3 `WindowsServer` hosts (all 5 WWPNs, one row per WWPN) and all 58/58 VLUN presentation rows match |
| Replication stage document | D22U27 + E18U31 `showrcopy` | PASS: partner `DHCI_B10K` (`CZ2D3209YV`, OS `10.5.60`), 6 pre-existing Sync groups, Failover test section |
| Initialisation stage document | D22U27 read-only CLI | PASS: `initialisation` (815 KB) + `full` (829 KB); `discovery_zoning`/`provisioning`/`replication` return HTTP 404; omits post-init chapters and Change record |
| Switch-unread fallback (first run) | F1/F2 auth rejected | PASS: explicit `Not collected in this run` notes in Fabric A/B, discovery-parity fallback labelled `(from discovery; switch not read)`, and surfaced in UI *Check before sending* |
| Cleanliness & UI | All 6 `.docx` + 1366×768 browser | PASS: zero `None`, `Error!`, or unfilled `<...>` placeholders; zero console write commands (`137` and `32` read-only commands); zero browser console errors |
