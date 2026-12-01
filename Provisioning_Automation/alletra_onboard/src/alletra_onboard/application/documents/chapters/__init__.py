"""Chapter registry covering every key in ``domain.asbuilt.CHAPTER_ORDER`` (ADR 0034)."""

from __future__ import annotations

from alletra_onboard.application.documents.chapters.base import Chapter
from alletra_onboard.application.documents.chapters.change_record import CHANGE_RECORD_CHAPTER
from alletra_onboard.application.documents.chapters.existing_sections import (
    ARRAY_PORTS_CHAPTER,
    FAILOVER_CHAPTER,
    FILE_SERVICE_CHAPTER,
    REPLICATION_CHAPTER,
    SNAPSHOTS_CHAPTER,
)
from alletra_onboard.application.documents.chapters.fabric import FABRIC_CHAPTER
from alletra_onboard.application.documents.chapters.front_matter import FRONT_MATTER_CHAPTER
from alletra_onboard.application.documents.chapters.handover_ch import HANDOVER_CHAPTER
from alletra_onboard.application.documents.chapters.provisioning import PROVISIONING_CHAPTER
from alletra_onboard.application.documents.chapters.template_sections import (
    ARRAY_CONFIG_CHAPTER,
    HEALTH_CHAPTER,
    INVENTORY_CHAPTER,
)
from alletra_onboard.application.documents.chapters.zoning import ZONING_CHAPTER
from alletra_onboard.domain.asbuilt import CHAPTER_ORDER

_ALL: tuple[Chapter, ...] = (
    FRONT_MATTER_CHAPTER,
    ARRAY_CONFIG_CHAPTER,
    INVENTORY_CHAPTER,
    HEALTH_CHAPTER,
    HANDOVER_CHAPTER,
    FABRIC_CHAPTER,
    ARRAY_PORTS_CHAPTER,
    ZONING_CHAPTER,
    PROVISIONING_CHAPTER,
    SNAPSHOTS_CHAPTER,
    FILE_SERVICE_CHAPTER,
    REPLICATION_CHAPTER,
    FAILOVER_CHAPTER,
    CHANGE_RECORD_CHAPTER,
)

CHAPTERS: dict[str, Chapter] = {ch.key: ch for ch in _ALL}

if set(CHAPTERS) != set(CHAPTER_ORDER):  # pragma: no cover - invariant guard
    raise RuntimeError("CHAPTERS registry must cover every key in CHAPTER_ORDER")
