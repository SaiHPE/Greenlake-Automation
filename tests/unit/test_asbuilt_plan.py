"""SPEC-032 R1 / ADR 0034: step-registry document mapping and pure document planner."""

from __future__ import annotations

from alletra_onboard.domain.asbuilt import (
    CH_ARRAY_CONFIG,
    CH_ARRAY_PORTS,
    CH_CHANGE_RECORD,
    CH_FABRIC,
    CH_FAILOVER,
    CH_FILE_SERVICE,
    CH_FRONT_MATTER,
    CH_HANDOVER,
    CH_HEALTH,
    CH_INVENTORY,
    CH_PROVISIONING,
    CH_REPLICATION,
    CH_SNAPSHOTS,
    CH_ZONING,
    CHAPTER_ORDER,
    DOCUMENT_TITLES,
    FULL_BASE_CHAPTERS,
    DocumentKind,
    documents_for,
)
from alletra_onboard.domain.workflow import STEP_REGISTRY, RunMode


def test_step_registry_maps_every_step_per_spec_032_r1():
    expected = {
        "greenlake": ("initialisation", (CH_ARRAY_CONFIG, CH_INVENTORY, CH_HEALTH, CH_HANDOVER)),
        "cloudinit": ("initialisation", (CH_ARRAY_CONFIG, CH_INVENTORY, CH_HEALTH, CH_HANDOVER)),
        "dscc": ("initialisation", (CH_ARRAY_CONFIG, CH_INVENTORY, CH_HEALTH, CH_HANDOVER)),
        "discover": ("discovery_zoning", (CH_ARRAY_CONFIG, CH_FABRIC)),
        "ports": ("discovery_zoning", (CH_ARRAY_PORTS,)),
        "zoning": ("discovery_zoning", (CH_FABRIC, CH_ZONING)),
        "migrate": ("", ()),
        "provision": ("provisioning", (CH_PROVISIONING,)),
        "replicate": ("replication", (CH_REPLICATION,)),
        "failover_test": ("replication", (CH_FAILOVER,)),
        "snapshots": ("provisioning", (CH_SNAPSHOTS,)),
        "verify": ("", ()),
        "asbuilt": ("", ()),
    }
    actual = {s.key: (s.document, s.chapters) for s in STEP_REGISTRY}
    assert actual == expected


def test_chapter_order_has_front_matter_first_and_change_record_last():
    assert CHAPTER_ORDER[0] == CH_FRONT_MATTER
    assert CHAPTER_ORDER[-1] == CH_CHANGE_RECORD
    assert len(set(CHAPTER_ORDER)) == len(CHAPTER_ORDER)
    assert set(FULL_BASE_CHAPTERS) < set(CHAPTER_ORDER)


def test_documents_for_full_onboarding():
    plans = documents_for(RunMode.FULL_ONBOARDING)
    assert [p.kind for p in plans] == [DocumentKind.INITIALISATION, DocumentKind.FULL]
    init, full = plans
    assert init.title == DOCUMENT_TITLES[DocumentKind.INITIALISATION]
    assert init.chapters == (CH_FRONT_MATTER, CH_ARRAY_CONFIG, CH_INVENTORY, CH_HEALTH, CH_HANDOVER)
    assert full.title == DOCUMENT_TITLES[DocumentKind.FULL]
    assert full.chapters[0] == CH_FRONT_MATTER and full.chapters[-1] == CH_CHANGE_RECORD
    assert set(FULL_BASE_CHAPTERS) <= set(full.chapters)
    assert CH_FABRIC not in full.chapters and CH_REPLICATION not in full.chapters


def test_documents_for_provision_only():
    plans = documents_for(RunMode.PROVISION_ONLY)
    assert [p.kind for p in plans] == [
        DocumentKind.DISCOVERY_ZONING,
        DocumentKind.PROVISIONING,
        DocumentKind.FULL,
    ]
    assert plans[0].chapters == (CH_FRONT_MATTER, CH_ARRAY_CONFIG, CH_FABRIC, CH_ARRAY_PORTS, CH_ZONING)
    assert plans[1].chapters == (CH_FRONT_MATTER, CH_PROVISIONING)
    assert CH_FABRIC in plans[-1].chapters and CH_ZONING in plans[-1].chapters


def test_documents_for_both_and_replicate():
    both = documents_for(RunMode.BOTH)
    assert [p.kind for p in both] == [
        DocumentKind.INITIALISATION,
        DocumentKind.DISCOVERY_ZONING,
        DocumentKind.PROVISIONING,
        DocumentKind.FULL,
    ]
    rep = documents_for(RunMode.REPLICATE)
    assert [p.kind for p in rep] == [
        DocumentKind.DISCOVERY_ZONING,
        DocumentKind.PROVISIONING,
        DocumentKind.REPLICATION,
        DocumentKind.FULL,
    ]
    assert rep[2].chapters == (CH_FRONT_MATTER, CH_REPLICATION, CH_FAILOVER)


def test_documents_for_verify_only_produces_only_full():
    plans = documents_for(RunMode.VERIFY_ONLY)
    assert [p.kind for p in plans] == [DocumentKind.FULL]
    expected_base = tuple(c for c in CHAPTER_ORDER if c in FULL_BASE_CHAPTERS)
    assert plans[0].chapters == (CH_FRONT_MATTER, *expected_base, CH_CHANGE_RECORD)


def test_documents_for_custom_selections_respect_canonical_and_registry_order():
    # Reversed custom input still yields stage documents in registry order and chapters in canonical order
    plans = documents_for(RunMode.CUSTOM, selected_steps=["failover_test", "provision", "zoning", "snapshots"])
    assert [p.kind for p in plans] == [
        DocumentKind.DISCOVERY_ZONING,
        DocumentKind.PROVISIONING,
        DocumentKind.REPLICATION,
        DocumentKind.FULL,
    ]
    assert plans[0].chapters == (CH_FRONT_MATTER, CH_FABRIC, CH_ZONING)
    assert plans[1].chapters == (CH_FRONT_MATTER, CH_PROVISIONING, CH_SNAPSHOTS)
    assert plans[2].chapters == (CH_FRONT_MATTER, CH_FAILOVER)
    # Full still carries base chapters + enabled step chapters + change_record
    full_ch = plans[-1].chapters
    assert full_ch[0] == CH_FRONT_MATTER and full_ch[-1] == CH_CHANGE_RECORD
    assert CH_FILE_SERVICE in full_ch and CH_ZONING in full_ch and CH_FAILOVER in full_ch
    assert CH_REPLICATION not in full_ch

    # Custom with only non-document steps produces only Full
    only_full = documents_for(RunMode.CUSTOM, selected_steps=["verify", "asbuilt"])
    assert [p.kind for p in only_full] == [DocumentKind.FULL]
    expected_base = tuple(c for c in CHAPTER_ORDER if c in FULL_BASE_CHAPTERS)
    assert only_full[0].chapters == (CH_FRONT_MATTER, *expected_base, CH_CHANGE_RECORD)
