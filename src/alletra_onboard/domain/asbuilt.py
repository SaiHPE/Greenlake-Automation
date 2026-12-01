"""Pure as-built document and chapter plan (SPEC-032 R1–R2, ADR 0034).

Documents come strictly from `STEP_REGISTRY` in `domain/workflow.py`: one stage document per
distinct `StepDef.document` of the run's enabled steps, in registry order, followed by the Full
document. No I/O, no formatting.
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
    DISCOVERY_ZONING = "discovery_zoning"
    PROVISIONING = "provisioning"
    REPLICATION = "replication"
    FULL = "full"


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
CH_CHANGE_RECORD: Final[str] = "change_record"

#: Canonical chapter order across every document: front matter first, change record last.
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
    CH_CHANGE_RECORD,
)

#: Base chapters always included in the Full document (SPEC-032 R2).
FULL_BASE_CHAPTERS: Final[tuple[str, ...]] = (
    CH_ARRAY_CONFIG,
    CH_INVENTORY,
    CH_HEALTH,
    CH_HANDOVER,
    CH_PROVISIONING,
    CH_ARRAY_PORTS,
    CH_FILE_SERVICE,
)

DOCUMENT_TITLES: Final[MappingProxyType[DocumentKind, str]] = MappingProxyType({
    DocumentKind.INITIALISATION: "Array Initialisation As-Built",
    DocumentKind.DISCOVERY_ZONING: "Discovery and SAN Zoning As-Built",
    DocumentKind.PROVISIONING: "Storage Provisioning As-Built",
    DocumentKind.REPLICATION: "Replication As-Built",
    DocumentKind.FULL: "Full Deployment As-Built",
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


def documents_for(mode: RunMode, selected_steps: list[str] | None = None) -> list[DocumentPlan]:
    """Return the documents for a run: stage documents in registry order, then Full (SPEC-032 R1–R2)."""
    steps = enabled_steps(mode, selected_steps)
    stage_chapters: dict[DocumentKind, set[str]] = {}
    all_step_chapters: set[str] = set()
    for step in steps:
        all_step_chapters.update(step.chapters)
        if not step.document:
            continue
        kind = DocumentKind(step.document)
        stage_chapters.setdefault(kind, set()).update(step.chapters)

    plans = [
        DocumentPlan(
            kind=kind,
            title=DOCUMENT_TITLES[kind],
            chapters=_ordered_chapters({CH_FRONT_MATTER, *chapters}),
        )
        for kind, chapters in stage_chapters.items()
    ]
    full_chapters = _ordered_chapters(
        {CH_FRONT_MATTER, *FULL_BASE_CHAPTERS, *all_step_chapters, CH_CHANGE_RECORD},
    )
    plans.append(
        DocumentPlan(
            kind=DocumentKind.FULL,
            title=DOCUMENT_TITLES[DocumentKind.FULL],
            chapters=full_chapters,
        ),
    )
    return plans
