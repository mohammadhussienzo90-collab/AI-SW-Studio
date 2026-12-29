"""Architectural Ports (Python Protocols & ABC Base) for AI Software Studio.

Defines clean, swappable interface boundaries without heavy DI frameworks:
- `RunnerPort` — implemented today by `projects.runner` (Gate G4 / I4-B).
- `AIProviderPort` — reserved contract for deferred BYOK providers (I4-E).
- `VoiceAdapterPort` — reserved contract for deferred voice intake (I4-D).
- `ClockPort` — optional deterministic clock injection for testable deadlines.
- `BaseExportAdapter` — ABC example enforcing shared secret redaction before serialization.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
from pathlib import Path
from typing import Protocol, runtime_checkable

from .evidence import redact_sensitive_text
from .models import Project
from .traceability import ServiceResult


@runtime_checkable
class ClockPort(Protocol):
    def local_today(self) -> date:
        """Return the current local calendar date."""


@runtime_checkable
class RunnerPort(Protocol):
    def run_action(
        self,
        actor,
        project: Project,
        *,
        action_id: str,
        declared_files: list[str],
        source_root: Path | None = None,
    ) -> ServiceResult:
        """Execute an allowlisted, isolated, redacted, resource-capped action."""


@runtime_checkable
class AIProviderPort(Protocol):
    def complete_redacted(
        self,
        prompt: str,
        *,
        max_cost_usd: float = 0.0,
        allow_egress: bool = False,
    ) -> ServiceResult:
        """Reserved I4-E contract: deny-by-default egress with redaction & cost cap."""


@runtime_checkable
class VoiceAdapterPort(Protocol):
    def transcribe_for_confirmation(self, audio_path: Path) -> ServiceResult:
        """Reserved I4-D contract: return editable transcript awaiting human confirmation."""


class BaseExportAdapter(ABC):
    """Abstract base sharing mandatory secret redaction across export formats."""

    def redact_text(self, text: str) -> str:
        return redact_sensitive_text(text)

    @abstractmethod
    def serialize(self, payload: dict) -> bytes:
        """Subclasses must implement target format serialization (JSON, CSV, etc.)."""
