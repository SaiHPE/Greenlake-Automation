"""Pure per-activity as-built document and chapter plan (SPEC-032 R1–R2, ADR 0034).

Documents come strictly from `STEP_REGISTRY` in `domain/workflow.py`: one activity document per
distinct `StepDef.document` of the run's enabled steps, in registry order. Activities are never
combined into one monolithic document. When a run has no stage-producing steps (for example
`VERIFY_ONLY`), the live array state is rendered into its per-activity documents. No I/O, no
formatting.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from alletra_onboard.domain.models import RunMode
from alletra_onboard.domain.workflow import enabled_steps


class DocumentKind(StrEnum):
    INITIALISATION = "initialisation"
    DISCOVERY_ZONING_PROVISIONING = "discovery_zoning_provisioning"
    REPLICATION = "replication"


CH_FRONT_MATTER: Final[str] = "front_matter"
CH_ARRAY_CONFIG: Final[str] = "array_config"
CH_INVENTORY: Final[str] = "inventory"
CH_HEALTH: Final[str] = "health"
CH_HANDOVER: Final[str] = "handover"
CH_FABRIC: Final[str] = "fabric"
CH_ARRAY_PORTS: Final[str] = "array_ports"
CH_ZONING: Final[str] = "zoning"
CH_PROVISIONING: Final[str] = "provisioning"
CH_SNAPSHOTS: Final[str] = "snapshots"
CH_FILE_SERVICE: Final[str] = "file_service"
CH_REPLICATION: Final[str] = "replication"
CH_FAILOVER: Final[str] = "failover"

#: Canonical chapter order across every activity document: front matter first.
CHAPTER_ORDER: Final[tuple[str, ...]] = (
    CH_FRONT_MATTER,
    CH_ARRAY_CONFIG,
    CH_INVENTORY,
    CH_HEALTH,
    CH_HANDOVER,
    CH_FABRIC,
    CH_ARRAY_PORTS,
    CH_ZONING,
    CH_PROVISIONING,
    CH_SNAPSHOTS,
    CH_FILE_SERVICE,
    CH_REPLICATION,
    CH_FAILOVER,
)

#: Default chapters per activity when verifying an existing array without executing stage steps.
_LIVE_INIT_CHAPTERS: Final[tuple[str, ...]] = (
    CH_ARRAY_CONFIG,
    CH_INVENTORY,
    CH_HEALTH,
    CH_HANDOVER,
)
_LIVE_DZP_CHAPTERS: Final[tuple[str, ...]] = (
    CH_ARRAY_CONFIG,
    CH_FABRIC,
    CH_ARRAY_PORTS,
    CH_ZONING,
    CH_PROVISIONING,
    CH_FILE_SERVICE,
)

DOCUMENT_TITLES: Final[MappingProxyType[DocumentKind, str]] = MappingProxyType({
    DocumentKind.INITIALISATION: "Array Initialisation As-Built",
    DocumentKind.DISCOVERY_ZONING_PROVISIONING: "Discovery, SAN Zoning and Storage Provisioning As-Built",
    DocumentKind.REPLICATION: "Replication As-Built",
})


@dataclass(frozen=True)
class DocumentPlan:
    kind: DocumentKind
    title: str
    chapters: tuple[str, ...]


def _ordered_chapters(keys: set[str]) -> tuple[str, ...]:
    unknown = keys - set(CHAPTER_ORDER)
    if unknown:
        raise ValueError(f"unknown as-built chapter(s): {', '.join(sorted(unknown))}")
    return tuple(ch for ch in CHAPTER_ORDER if ch in keys)


def documents_for(
    mode: RunMode,
    selected_steps: list[str] | None = None,
    *,
    include_replication: bool = False,
) -> list[DocumentPlan]:
    """Return the per-activity documents for a run in registry order (never clubbed into one)."""
    steps = enabled_steps(mode, selected_steps)
    stage_chapters: dict[DocumentKind, set[str]] = {}
    for step in steps:
        if not step.document:
            continue
        kind = DocumentKind(step.document)
        stage_chapters.setdefault(kind, set()).update(step.chapters)

    if not stage_chapters:
        stage_chapters[DocumentKind.INITIALISATION] = set(_LIVE_INIT_CHAPTERS)
        stage_chapters[DocumentKind.DISCOVERY_ZONING_PROVISIONING] = set(_LIVE_DZP_CHAPTERS)
        if include_replication:
            stage_chapters[DocumentKind.REPLICATION] = {CH_REPLICATION}

    return [
        DocumentPlan(
            kind=kind,
            title=DOCUMENT_TITLES[kind],
            chapters=_ordered_chapters({CH_FRONT_MATTER, *chapters}),
        )
        for kind, chapters in stage_chapters.items()
    ]
