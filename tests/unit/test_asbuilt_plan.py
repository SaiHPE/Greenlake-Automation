"""SPEC-032 R1 / ADR 0034: step-registry per-activity document mapping and pure document planner."""

from __future__ import annotations

from alletra_onboard.domain.asbuilt import (
    CH_ARRAY_CONFIG,
    CH_ARRAY_PORTS,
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
    DocumentKind,
    documents_for,
)
from alletra_onboard.domain.workflow import STEP_REGISTRY, RunMode


def test_step_registry_maps_every_step_per_activity():
    expected = {
        "greenlake": ("initialisation", (CH_ARRAY_CONFIG, CH_INVENTORY, CH_HEALTH, CH_HANDOVER)),
        "cloudinit": ("initialisation", (CH_ARRAY_CONFIG, CH_INVENTORY, CH_HEALTH, CH_HANDOVER)),
        "dscc": ("initialisation", (CH_ARRAY_CONFIG, CH_INVENTORY, CH_HEALTH, CH_HANDOVER)),
        "discover": ("discovery_zoning_provisioning", (CH_ARRAY_CONFIG, CH_FABRIC)),
        "ports": ("discovery_zoning_provisioning", (CH_ARRAY_PORTS,)),
        "zoning": ("discovery_zoning_provisioning", (CH_FABRIC, CH_ZONING)),
        "migrate": ("", ()),
        "provision": ("discovery_zoning_provisioning", (CH_PROVISIONING, CH_FILE_SERVICE)),
        "replicate": ("replication", (CH_REPLICATION,)),
        "failover_test": ("replication", (CH_FAILOVER,)),
        "snapshots": ("discovery_zoning_provisioning", (CH_SNAPSHOTS,)),
        "verify": ("", ()),
        "asbuilt": ("", ()),
    }
    actual = {s.key: (s.document, s.chapters) for s in STEP_REGISTRY}
    assert actual == expected


def test_chapter_order_has_front_matter_first_and_no_duplicates():
    assert CHAPTER_ORDER[0] == CH_FRONT_MATTER
    assert len(set(CHAPTER_ORDER)) == len(CHAPTER_ORDER)
    assert set(DocumentKind) == {
        DocumentKind.INITIALISATION,
        DocumentKind.DISCOVERY_ZONING_PROVISIONING,
        DocumentKind.REPLICATION,
    }


def test_documents_for_full_onboarding_produces_only_initialisation():
    plans = documents_for(RunMode.FULL_ONBOARDING)
    assert [p.kind for p in plans] == [DocumentKind.INITIALISATION]
    init = plans[0]
    assert init.title == DOCUMENT_TITLES[DocumentKind.INITIALISATION]
    assert init.chapters == (CH_FRONT_MATTER, CH_ARRAY_CONFIG, CH_INVENTORY, CH_HEALTH, CH_HANDOVER)


def test_documents_for_provision_only_combines_dzp_into_one_activity():
    plans = documents_for(RunMode.PROVISION_ONLY)
    assert [p.kind for p in plans] == [DocumentKind.DISCOVERY_ZONING_PROVISIONING]
    assert plans[0].chapters == (
        CH_FRONT_MATTER,
        CH_ARRAY_CONFIG,
        CH_FABRIC,
        CH_ARRAY_PORTS,
        CH_ZONING,
        CH_PROVISIONING,
        CH_FILE_SERVICE,
    )


def test_documents_for_both_and_replicate_never_club_activities():
    both = documents_for(RunMode.BOTH)
    assert [p.kind for p in both] == [
        DocumentKind.INITIALISATION,
        DocumentKind.DISCOVERY_ZONING_PROVISIONING,
    ]
    rep = documents_for(RunMode.REPLICATE)
    assert [p.kind for p in rep] == [
        DocumentKind.DISCOVERY_ZONING_PROVISIONING,
        DocumentKind.REPLICATION,
    ]
    assert rep[1].chapters == (CH_FRONT_MATTER, CH_REPLICATION, CH_FAILOVER)


def test_documents_for_verify_only_produces_live_per_activity_docs():
    plans = documents_for(RunMode.VERIFY_ONLY)
    assert [p.kind for p in plans] == [
        DocumentKind.INITIALISATION,
        DocumentKind.DISCOVERY_ZONING_PROVISIONING,
    ]
    plans_with_rc = documents_for(RunMode.VERIFY_ONLY, include_replication=True)
    assert [p.kind for p in plans_with_rc] == [
        DocumentKind.INITIALISATION,
        DocumentKind.DISCOVERY_ZONING_PROVISIONING,
        DocumentKind.REPLICATION,
    ]


def test_documents_for_custom_selections_respect_canonical_and_registry_order():
    # Reversed custom input still yields per-activity documents in registry order and chapters in canonical order
    plans = documents_for(RunMode.CUSTOM, selected_steps=["failover_test", "provision", "zoning", "snapshots"])
    assert [p.kind for p in plans] == [
        DocumentKind.DISCOVERY_ZONING_PROVISIONING,
        DocumentKind.REPLICATION,
    ]
    assert plans[0].chapters == (
        CH_FRONT_MATTER,
        CH_FABRIC,
        CH_ZONING,
        CH_PROVISIONING,
        CH_SNAPSHOTS,
        CH_FILE_SERVICE,
    )
    assert plans[1].chapters == (CH_FRONT_MATTER, CH_FAILOVER)

    # Custom with every activity still keeps all 3 activities strictly separate
    all_plans = documents_for(
        RunMode.CUSTOM,
        selected_steps=["greenlake", "discover", "ports", "zoning", "provision", "replicate", "failover_test"],
    )
    assert [p.kind for p in all_plans] == [
        DocumentKind.INITIALISATION,
        DocumentKind.DISCOVERY_ZONING_PROVISIONING,
        DocumentKind.REPLICATION,
    ]
