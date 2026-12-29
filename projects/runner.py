"""Gate G4 / I4-B Controlled Isolated Runner.

Implements:
- Deny-by-default action allowlist (shell=False always).
- Isolated temporary copy containing only safe declared relative files
  (reusing `_resolve_safe_repo_file` from `projects.evidence`).
- Scrubbed subprocess environment (no DJANGO_SECRET_KEY / API keys / tokens).
- Hard timeout and external `threading.Event` cancellation with clean kill.
- Runtime SECRET_KEY & credential pattern redaction + strict byte cap on stdout/stderr.
- Local-only cost ceiling (`MAX_COST_USD = 0.0`).
- Fake verification runner recording `CandidateManifest`, `EvidenceRecord`, and
  `ActivityLog` atomically inside `transaction.atomic()`.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from django.db import transaction

from .evidence import (
    _default_repo_root,
    _resolve_safe_repo_file,
    record_candidate_manifest,
    record_evidence,
    redact_sensitive_text,
)
from .models import EvidenceRecord, Project, VerificationCase
from .permissions import can_edit_project
from .traceability import ServiceResult

MAX_OUTPUT_BYTES = 16384
DEFAULT_TIMEOUT_SECONDS = 15.0
MAX_COST_USD = 0.0

_SCRUBBED_ENV_SUBSTRINGS = ('SECRET', 'KEY', 'TOKEN', 'PASSWORD', 'CREDENTIAL')

ALLOWED_ACTIONS: dict[str, list[str]] = {
    'compileall_check': [sys.executable, '-m', 'compileall', '-q', '.'],
    'custom_test_probe': [],  # Only usable when caller provides internal `_test_command`
}


def _scrubbed_env() -> dict[str, str]:
    clean: dict[str, str] = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if any(marker in upper for marker in _SCRUBBED_ENV_SUBSTRINGS):
            continue
        clean[name] = value
    clean['PYTHONDONTWRITEBYTECODE'] = '1'
    return clean


def _redact_and_cap(raw: bytes | str | None, max_bytes: int = MAX_OUTPUT_BYTES) -> str:
    if raw is None:
        return ''
    text = raw.decode('utf-8', errors='replace') if isinstance(raw, bytes) else raw
    redacted = redact_sensitive_text(text)
    encoded = redacted.encode('utf-8')
    if len(encoded) <= max_bytes:
        return redacted
    marker = '\n...[TRUNCATED]'
    budget = max(0, max_bytes - len(marker.encode('utf-8')))
    return encoded[:budget].decode('utf-8', errors='ignore') + marker


def _copy_safe_files(source_root: Path, declared_files: list[str], dest_root: Path) -> ServiceResult | None:
    if not declared_files:
        return ServiceResult('validation_error', message='At least one declared file is required.')
    for raw in declared_files:
        norm, resolved, err = _resolve_safe_repo_file(source_root, raw)
        if err or resolved is None or norm is None:
            return ServiceResult('validation_error', message=err or f'Invalid path: {raw}')
        dest = dest_root / norm
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(resolved, dest)
    return None


def run_controlled_action(
    actor,
    project: Project,
    *,
    action_id: str,
    source_root: Path | None = None,
    declared_files: list[str],
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    estimated_cost_usd: float = 0.0,
    cancel_event: threading.Event | None = None,
    _test_command: list[str] | None = None,
) -> ServiceResult:
    if not can_edit_project(actor, project):
        return ServiceResult('denied', message='Not permitted to run controlled actions for this project.')

    if not action_id or action_id not in ALLOWED_ACTIONS:
        return ServiceResult('denied', message=f'Action not in allowlist: {action_id!r}')

    if (
        not isinstance(estimated_cost_usd, (int, float))
        or math.isnan(estimated_cost_usd)
        or estimated_cost_usd < 0.0
        or estimated_cost_usd > MAX_COST_USD
    ):
        return ServiceResult(
            'blocked',
            message=f'Estimated cost {estimated_cost_usd!r} exceeds or violates local cost cap ${MAX_COST_USD:.2f}.',
        )

    if (
        not isinstance(timeout_seconds, (int, float))
        or math.isnan(timeout_seconds)
        or math.isinf(timeout_seconds)
        or timeout_seconds <= 0.0
    ):
        return ServiceResult(
            'validation_error',
            message='timeout_seconds must be a finite positive number.',
        )

    if cancel_event is not None and cancel_event.is_set():
        return ServiceResult('blocked', message='Execution canceled before start.')

    if action_id == 'custom_test_probe':
        if not _test_command or not isinstance(_test_command, list):
            return ServiceResult('denied', message='custom_test_probe requires an explicit internal command.')
        command = list(_test_command)
    else:
        command = list(ALLOWED_ACTIONS[action_id])

    root = Path(source_root) if source_root is not None else _default_repo_root()
    with TemporaryDirectory() as sandbox:
        sandbox_path = Path(sandbox)
        copy_err = _copy_safe_files(root, declared_files, sandbox_path)
        if copy_err is not None:
            return copy_err

        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        max_raw_keep = MAX_OUTPUT_BYTES * 2

        def _drain(stream, bucket: list[bytes]) -> None:
            kept = 0
            try:
                while True:
                    chunk = stream.read(4096)
                    if not chunk:
                        break
                    if kept < max_raw_keep:
                        bucket.append(chunk[: max_raw_keep - kept])
                        kept += len(chunk)
            finally:
                stream.close()

        proc = subprocess.Popen(
            command,
            cwd=str(sandbox_path),
            env=_scrubbed_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
        t_out.start()
        t_err.start()

        deadline = time.monotonic() + float(timeout_seconds)
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.kill()
                    proc.wait(timeout=5)
                    t_out.join(timeout=2)
                    t_err.join(timeout=2)
                    return ServiceResult('blocked', message='Execution canceled by caller.')
                if time.monotonic() >= deadline:
                    proc.kill()
                    proc.wait(timeout=5)
                    t_out.join(timeout=2)
                    t_err.join(timeout=2)
                    return ServiceResult(
                        'blocked',
                        message=f'Execution blocked: timeout exceeded ({timeout_seconds}s).',
                    )
                time.sleep(0.02)
            t_out.join(timeout=5)
            t_err.join(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        out_bytes = b''.join(out_chunks)
        err_bytes = b''.join(err_chunks)

    stdout_clean = _redact_and_cap(out_bytes)
    stderr_clean = _redact_and_cap(err_bytes)
    return ServiceResult(
        'ok' if proc.returncode == 0 else 'blocked',
        payload={
            'action_id': action_id,
            'exit_code': proc.returncode,
            'stdout': stdout_clean,
            'stderr': stderr_clean,
        },
        message=f"Action '{action_id}' finished with exit code {proc.returncode}.",
    )


def run_fake_verification(
    actor,
    project: Project,
    case: VerificationCase,
    *,
    source_root: Path | None = None,
    declared_files: list[str],
    candidate_id: str = 'cand-fake',
    simulated_exit_code: int = 0,
    simulated_output: str = 'Fake verification completed.',
) -> ServiceResult:
    if case.task.project_id != project.id or not can_edit_project(actor, project):
        return ServiceResult('denied', message='Not permitted to run verification for this project.')

    root = Path(source_root) if source_root is not None else _default_repo_root()
    outcome = (
        EvidenceRecord.Outcome.PASSED
        if simulated_exit_code == 0
        else EvidenceRecord.Outcome.FAILED
    )
    redacted_out = _redact_and_cap(simulated_output)

    with transaction.atomic():
        cand_res = record_candidate_manifest(
            actor,
            project,
            candidate_id,
            declared_files,
            repo_root=root,
        )
        if cand_res.status != 'ok':
            return cand_res

        ev_res = record_evidence(
            actor,
            project,
            case,
            cand_res.payload,
            outcome,
            exit_code=simulated_exit_code,
        )
        if ev_res.status != 'ok':
            transaction.set_rollback(True)
            return ev_res

    return ServiceResult(
        'ok',
        payload={
            'candidate': cand_res.payload,
            'evidence': ev_res.payload,
            'exit_code': simulated_exit_code,
            'stdout': redacted_out,
        },
        message=f"Fake verification recorded {outcome.upper()} on {candidate_id}.",
    )


class ControlledRunnerAdapter:
    """Thin adapter conforming `projects.runner` to `projects.ports.RunnerPort`."""

    def run_action(
        self,
        actor,
        project: Project,
        *,
        action_id: str,
        declared_files: list[str],
        source_root: Path | None = None,
    ) -> ServiceResult:
        return run_controlled_action(
            actor,
            project,
            action_id=action_id,
            declared_files=declared_files,
            source_root=source_root,
        )
