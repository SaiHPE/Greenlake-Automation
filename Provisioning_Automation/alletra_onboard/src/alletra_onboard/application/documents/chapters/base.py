"""Chapter contract for as-built document composition (SPEC-032, ADR 0034)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from alletra_onboard.application.documents.snapshot import AsBuiltSnapshot

ChapterRenderer = Callable[[Any, AsBuiltSnapshot, list[str]], None]


@dataclass(frozen=True)
class Chapter:
    """One self-contained chapter rendered into a python-docx Document from an immutable snapshot."""

    key: str
    title: str
    render: ChapterRenderer
