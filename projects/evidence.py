"""Gate G2 services: Manual Editor Handoff (I2-02) & Verification/Evidence/Acceptance (I2-03).

Enforces:
- TH-1: Safe relative path validation, symlink rejection, sensitive path denylist, file cap.
- TH-4: Runtime SECRET_KEY & credential pattern redaction before packet copy/export.
- T7: Manifest freshness & mandatory case checks (no founder override bypass).
- GAP-3: Founder-only accept_task_delivery & request_task_rework with atomic expected_version.
"""

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import F

from .models import (
    ActivityLog,
    ApprovalEvent,
    ArchitectureDecision,
    CandidateManifest,
    EvidenceRecord,
    Project,
    Requirement,
    RequirementRevision,
    Tag,
    Task,
    VerificationCase,
)
from .permissions import can_accept_as_founder, can_edit_project, is_authenticated
from .services import log_activity
from .traceability import ServiceResult

MAX_MANIFEST_FILES = 2000

DENIED_DIR_NAMES = {'.git', '.venv', 'venv', '__pycache__'}
DENIED_FILE_NAMES = {'.env', 'db.sqlite3', 'db.sqlite3-journal'}
DENIED_SUFFIXES = {'.pem', '.key', '.p12', '.pfx', '.sqlite3'}

SECRET_PATTERNS = [
    re.compile(r'(?i)(django_secret_key|secret_key|api[_-]?key|access[_-]?token|password)\s*[:=]\s*[^\s,\'"`]+'),
    re.compile(r'django-insecure-[^\s,\'"`]+'),
    re.compile(r'\b(?:ghp|gho|github_pat)_[A-Za-z0-9_]{10,}\b'),
    re.compile(r'\bsk-[A-Za-z0-9_-]{12,}\b'),
]


def _default_repo_root() -> Path:
    return Path(settings.BASE_DIR)


def _is_denied_relative_path(rel_str: str) -> bool:
    normalized = rel_str.replace('\\', '/').strip()
    if not normalized:
        return True
    p = Path(normalized)
    if p.is_absolute() or '..' in p.parts:
        return True
    lower_parts = [part.lower() for part in p.parts]
    if any(part in DENIED_DIR_NAMES for part in lower_parts):
        return True
    name_lower = p.name.lower()
    if name_lower in DENIED_FILE_NAMES or name_lower.startswith('.env.'):
        return True
    if p.suffix.lower() in DENIED_SUFFIXES:
        return True
    return False


def _resolve_safe_repo_file(root: Path, rel_str: str) -> tuple[str | None, Path | None, str | None]:
    normalized = rel_str.replace('\\', '/').strip()
    if _is_denied_relative_path(normalized):
        return None, None, f'Path not allowed: {rel_str}'

    root_resolved = root.resolve()
    candidate = root / normalized
    # Reject symlinks anywhere along the relative path before resolving
    cur = root
    for part in Path(normalized).parts:
        cur = cur / part
        if cur.is_symlink():
            return None, None, f'Symlink path not allowed: {rel_str}'

    if not candidate.exists() or not candidate.is_file():
        return None, None, f'File not found: {rel_str}'

    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(root_resolved):
        return None, None, f'Path escapes workspace root: {rel_str}'

    return normalized, resolved, None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _compute_manifest_digest(file_hashes: dict[str, str]) -> str:
    canonical = json.dumps(file_hashes, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(canonical).hexdigest()


def redact_sensitive_text(text: str) -> str:
    if not text:
        return ''
    out = text
    runtime_key = getattr(settings, 'SECRET_KEY', '') or ''
    if len(runtime_key) >= 16 and runtime_key in out:
        out = out.replace(runtime_key, '[REDACTED]')
    for pat in SECRET_PATTERNS:
        out = pat.sub('[REDACTED]', out)
    return out


def record_candidate_manifest(
    actor,
    project: Project,
    candidate_id: str,
    declared_paths: list[str],
    repo_root: Path | None = None,
    git_head: str = '',
) -> ServiceResult:
    if not can_edit_project(actor, project):
        return ServiceResult('denied', message='Not permitted to record candidates for this project.')

    clean_id = (candidate_id or '').strip()
    if not clean_id:
        return ServiceResult(
            'validation_error',
            message='Candidate ID is required.',
            field_errors={'candidate_id': ['This field is required.']},
        )
    if not declared_paths:
        return ServiceResult(
            'validation_error',
            message='At least one declared file is required.',
            field_errors={'declared_files': ['Provide at least one file path.']},
        )
    if len(declared_paths) > MAX_MANIFEST_FILES:
        return ServiceResult(
            'validation_error',
            message=f'Too many files (max {MAX_MANIFEST_FILES}).',
            field_errors={'declared_files': [f'Maximum {MAX_MANIFEST_FILES} files allowed.']},
        )

    root = Path(repo_root) if repo_root is not None else _default_repo_root()
    normalized_files = []
    file_hashes = {}
    for raw in declared_paths:
        norm, resolved, err = _resolve_safe_repo_file(root, raw)
        if err:
            return ServiceResult(
                'validation_error',
                message=err,
                field_errors={'declared_files': [err]},
            )
        if norm not in file_hashes:
            normalized_files.append(norm)
            file_hashes[norm] = _sha256_file(resolved)

    normalized_files.sort()
    digest = _compute_manifest_digest(file_hashes)

    with transaction.atomic():
        manifest = CandidateManifest.objects.create(
            project=project,
            candidate_id=clean_id,
            git_head=(git_head or '').strip()[:64],
            declared_files=normalized_files,
            file_hashes=file_hashes,
            digest=digest,
            recorded_by=actor,
        )
        log_activity(
            project,
            ActivityLog.Action.UPDATED,
            f"Recorded candidate '{manifest.candidate_id}' ({len(normalized_files)} file(s))",
            actor=actor,
        )

    return ServiceResult('ok', payload=manifest, message=f"Recorded candidate '{manifest.candidate_id}'.")


def check_manifest_freshness(
    candidate: CandidateManifest,
    repo_root: Path | None = None,
) -> tuple[bool, list[str]]:
    root = Path(repo_root) if repo_root is not None else _default_repo_root()
    changed = []
    current_hashes = {}
    for rel in candidate.declared_files:
        norm, resolved, err = _resolve_safe_repo_file(root, rel)
        if err or resolved is None:
            changed.append(rel)
            continue
        digest = _sha256_file(resolved)
        current_hashes[norm] = digest
        if candidate.file_hashes.get(norm) != digest:
            changed.append(rel)

    if changed:
        return False, changed
    if _compute_manifest_digest(current_hashes) != candidate.digest:
        return False, list(candidate.declared_files)
    return True, []


def record_evidence(
    actor,
    project: Project,
    case: VerificationCase,
    candidate: CandidateManifest,
    outcome: str,
    artifact_ref: str = '',
    exit_code: int | None = None,
) -> ServiceResult:
    if (
        case.task.project_id != project.id
        or candidate.project_id != project.id
        or not can_edit_project(actor, project)
    ):
        return ServiceResult('denied', message='Not permitted to record evidence for this project.')

    valid_outcomes = {choice[0] for choice in EvidenceRecord.Outcome.choices}
    if outcome not in valid_outcomes:
        return ServiceResult(
            'validation_error',
            message=f'Invalid outcome: {outcome}',
            field_errors={'outcome': ['Select a valid outcome.']},
        )

    if (
        outcome == EvidenceRecord.Outcome.PASSED
        and exit_code is not None
        and exit_code != 0
    ):
        return ServiceResult(
            'validation_error',
            message='UNVERIFIED: Cannot record PASSED outcome with a non-zero exit code.',
            field_errors={'exit_code': ['PASSED outcome requires exit_code 0 (or omitted for manual checks).']},
        )

    clean_ref = (artifact_ref or '').strip()
    if clean_ref:
        if len(clean_ref) > 255 or _is_denied_relative_path(clean_ref):
            return ServiceResult(
                'validation_error',
                message='Artifact reference must be a safe relative path (<= 255 chars).',
                field_errors={'artifact_ref': ['Invalid or disallowed artifact path.']},
            )

    with transaction.atomic():
        record = EvidenceRecord.objects.create(
            verification_case=case,
            case_version=case.frozen_version,
            requirement_revision=case.task.requirement_revision,
            candidate=candidate,
            outcome=outcome,
            artifact_ref=clean_ref,
            exit_code=exit_code,
            recorded_by=actor,
        )
        log_activity(
            project,
            ActivityLog.Action.UPDATED,
            f"Recorded evidence for {case.code} ({record.get_outcome_display()}) on {candidate.candidate_id}",
            actor=actor,
        )

    return ServiceResult('ok', payload=record, message=f'Recorded {record.get_outcome_display()} for {case.code}.')


def evaluate_acceptance(
    project: Project,
    task: Task,
    candidate: CandidateManifest,
    repo_root: Path | None = None,
) -> ServiceResult:
    if task.project_id != project.id or candidate.project_id != project.id:
        return ServiceResult('denied', message='Task or candidate does not belong to this project.')

    # CD-02 CE-1: Task must link to a currently accepted requirement revision (fresh DB read).
    from .models import RequirementRevision

    rev = (
        RequirementRevision.objects.select_related('requirement')
        .filter(pk=task.requirement_revision_id)
        .first()
        if task.requirement_revision_id is not None
        else None
    )
    if (
        rev is None
        or rev.status != RequirementRevision.Status.ACCEPTED
        or rev.requirement.current_revision_id != rev.pk
    ):
        return ServiceResult(
            'blocked',
            message=(
                'Acceptance blocked: UNVERIFIED — task must link to a current accepted '
                'requirement revision.'
            ),
            payload={'reasons': ['UNVERIFIED (DRIFT): requirement revision missing or superseded.']},
        )

    mandatory_cases = list(task.verification_cases.filter(is_mandatory=True))
    if not mandatory_cases:
        return ServiceResult(
            'blocked',
            message='Acceptance blocked: task has no mandatory verification cases.',
            payload={'reasons': ['No mandatory verification cases defined.']},
        )

    is_fresh, changed = check_manifest_freshness(candidate, repo_root=repo_root)
    if not is_fresh:
        return ServiceResult(
            'blocked',
            message=f"Acceptance blocked: candidate '{candidate.candidate_id}' is STALE ({', '.join(changed)}).",
            payload={'reasons': [f'STALE files: {", ".join(changed)}']},
        )

    latest_by_key: dict[tuple[int, int, int | None], EvidenceRecord] = {}
    for rec in EvidenceRecord.objects.filter(
        candidate=candidate,
        verification_case__in=mandatory_cases,
        requirement_revision_id=task.requirement_revision_id,
    ).order_by('-recorded_at', '-id'):
        key = (rec.verification_case_id, rec.case_version, rec.requirement_revision_id)
        if key not in latest_by_key:
            latest_by_key[key] = rec

    reasons = []
    for case in mandatory_cases:
        latest = latest_by_key.get(
            (case.id, case.frozen_version, task.requirement_revision_id)
        )
        if latest is None:
            reasons.append(f'{case.code}: NEVER RUN on {candidate.candidate_id}')
        elif latest.outcome != EvidenceRecord.Outcome.PASSED:
            reasons.append(f'{case.code}: {latest.get_outcome_display().upper()}')
        elif latest.exit_code is not None and latest.exit_code != 0:
            reasons.append(f'{case.code}: UNVERIFIED (PASSED with exit_code={latest.exit_code})')

    if reasons:
        return ServiceResult(
            'blocked',
            message='Acceptance blocked: ' + '; '.join(reasons),
            payload={'reasons': reasons},
        )

    return ServiceResult('ok', message='All mandatory verification cases are fresh and PASSED.')


def accept_task_delivery(
    actor,
    project: Project,
    task: Task,
    candidate: CandidateManifest,
    reason: str,
    expected_version: int,
    repo_root: Path | None = None,
) -> ServiceResult:
    if task.project_id != project.id or candidate.project_id != project.id:
        return ServiceResult('denied', message='Task or candidate does not belong to this project.')
    if not can_accept_as_founder(actor):
        return ServiceResult('denied', message='Only the founder may accept a delivered task.')

    # No founder override bypass on mandatory fresh passing evidence (D5-01 tightened rule)
    gate = evaluate_acceptance(project, task, candidate, repo_root=repo_root)
    if gate.status != 'ok':
        return gate

    with transaction.atomic():
        updated = Task.objects.filter(
            pk=task.pk,
            project=project,
            workflow_state=Task.WorkflowState.IN_REVIEW,
            version=expected_version,
        ).update(
            workflow_state=Task.WorkflowState.ACCEPTED,
            version=F('version') + 1,
        )
        if updated == 0:
            return ServiceResult(
                'conflict',
                message=f'Expected task in_review (v{expected_version}), but it changed.',
            )
        event = ApprovalEvent.objects.create(
            project=project,
            task=task,
            candidate=candidate,
            decision=ApprovalEvent.Decision.ACCEPTED,
            reason=(reason or '').strip(),
            actor=actor,
        )
        log_activity(
            project,
            ActivityLog.Action.UPDATED,
            f"Accepted task '{task.title}' on candidate {candidate.candidate_id}",
            actor=actor,
        )

    task.refresh_from_db()
    return ServiceResult('ok', payload=event, message=f"Accepted task '{task.title}'.")


def request_task_rework(
    actor,
    project: Project,
    task: Task,
    candidate: CandidateManifest,
    reason: str,
    expected_version: int,
) -> ServiceResult:
    if task.project_id != project.id or candidate.project_id != project.id:
        return ServiceResult('denied', message='Task or candidate does not belong to this project.')
    if not can_accept_as_founder(actor):
        return ServiceResult('denied', message='Only the founder may request rework.')

    clean_reason = (reason or '').strip()
    if not clean_reason:
        return ServiceResult(
            'validation_error',
            message='A rework reason is required.',
            field_errors={'reason': ['Please explain what needs rework.']},
        )

    with transaction.atomic():
        updated = Task.objects.filter(
            pk=task.pk,
            project=project,
            workflow_state=Task.WorkflowState.IN_REVIEW,
            version=expected_version,
        ).update(
            workflow_state=Task.WorkflowState.REWORK,
            version=F('version') + 1,
        )
        if updated == 0:
            return ServiceResult(
                'conflict',
                message=f'Expected task in_review (v{expected_version}), but it changed.',
            )
        event = ApprovalEvent.objects.create(
            project=project,
            task=task,
            candidate=candidate,
            decision=ApprovalEvent.Decision.REWORK,
            reason=clean_reason,
            actor=actor,
        )
        log_activity(
            project,
            ActivityLog.Action.UPDATED,
            f"Requested rework on task '{task.title}': {clean_reason[:120]}",
            actor=actor,
        )

    task.refresh_from_db()
    return ServiceResult('ok', payload=event, message=f"Requested rework on '{task.title}'.")


def build_editor_packet(
    actor,
    project: Project,
    task: Task,
    allowed_files: list[str] | None = None,
) -> ServiceResult:
    if task.project_id != project.id or not can_edit_project(actor, project):
        return ServiceResult('denied', message='Not permitted to build handoff packets for this project.')

    safe_files = []
    blocked_paths = []
    for path in allowed_files or []:
        if _is_denied_relative_path(path):
            blocked_paths.append(path)
        else:
            safe_files.append(path.replace('\\', '/').strip())

    active_adrs = list(
        ArchitectureDecision.objects.filter(
            project=project, status=ArchitectureDecision.Status.ACTIVE
        ).order_by('created_at', 'id')
    )
    cases = list(task.verification_cases.all())
    rev = task.requirement_revision

    lines = [
        '# MANUAL EDITOR HANDOFF PACKET (NO AUTO-EXECUTION)',
        '> Review this preview before copying into any external editor or AI tool.',
        '',
        f'Project: {project.title}',
        f'Task: {task.title} (state: {task.get_workflow_state_display()}, v{task.version})',
        '',
        '## Accepted Requirement Scope',
        rev.content if rev else '(No requirement revision linked)',
        '',
        '## Active Architecture Decisions',
    ]
    if active_adrs:
        for adr in active_adrs:
            lines.append(f'- {adr.title} (v{adr.version}): {adr.rationale}')
    else:
        lines.append('- None recorded')

    lines.append('')
    lines.append('## Mandatory Verification Cases')
    if cases:
        for case in cases:
            req_tag = 'MANDATORY' if case.is_mandatory else 'optional'
            lines.append(f'- {case.code} v{case.frozen_version} [{req_tag}]: {case.expected_outcome}')
    else:
        lines.append('- None defined yet')

    lines.append('')
    lines.append('## Allowed Files')
    lines.extend([f'- {f}' for f in safe_files] or ['- (Specify explicitly before editing)'])

    if blocked_paths:
        lines.append('')
        lines.append(f'## Omitted Sensitive Paths ({len(blocked_paths)})')
        lines.append('- Sensitive paths were omitted by ADR-005 policy.')

    redacted_text = redact_sensitive_text('\n'.join(lines))
    return ServiceResult(
        'ok',
        payload={
            'text': redacted_text,
            'allowed_files': safe_files,
            'blocked_paths': blocked_paths,
        },
        message='Editor handoff packet generated.',
    )


MAX_EXPORT_BYTES = 10 * 1024 * 1024


def summarize_test_bar(project: Project, repo_root: Path | None = None) -> dict:
    latest_candidate = project.candidates.first()
    manifest_fresh = True
    stale_files = []
    if latest_candidate is not None:
        manifest_fresh, stale_files = check_manifest_freshness(
            latest_candidate, repo_root=repo_root
        )

    counts = {
        'NEVER RUN': 0,
        'RUNNING': 0,
        'PASSED': 0,
        'FAILED': 0,
        'SKIPPED': 0,
        'STALE': 0,
        'UNVERIFIED': 0,
    }
    rows = []
    cases = list(
        VerificationCase.objects.filter(task__project=project).select_related('task')
    )
    latest_by_key: dict[tuple[int, int, int | None], EvidenceRecord] = {}
    if latest_candidate is not None and cases:
        for rec in EvidenceRecord.objects.filter(
            candidate=latest_candidate,
            verification_case__in=cases,
        ).order_by('-recorded_at', '-id'):
            key = (rec.verification_case_id, rec.case_version, rec.requirement_revision_id)
            if key not in latest_by_key:
                latest_by_key[key] = rec

    for case in cases:
        latest = None
        if latest_candidate is not None:
            latest = latest_by_key.get(
                (case.id, case.frozen_version, case.task.requirement_revision_id)
            )
        if latest is None:
            state_label = 'NEVER RUN'
        elif not manifest_fresh and latest.outcome in {
            EvidenceRecord.Outcome.PASSED,
            EvidenceRecord.Outcome.FAILED,
        }:
            state_label = 'STALE'
        else:
            state_label = latest.get_outcome_display().upper()
            if state_label not in counts:
                state_label = 'UNVERIFIED'

        counts[state_label] += 1
        rows.append(
            {
                'code': case.code,
                'task_title': case.task.title,
                'mandatory': case.is_mandatory,
                'state': state_label,
                'exit_code': latest.exit_code if latest else None,
            }
        )

    return {
        'candidate_id': latest_candidate.candidate_id if latest_candidate else 'None',
        'manifest_fresh': manifest_fresh,
        'stale_files': stale_files,
        'counts': counts,
        'rows': rows,
    }


def export_project(actor, project: Project) -> ServiceResult:
    if not can_edit_project(actor, project):
        return ServiceResult('denied', message='Not permitted to export this project.')

    activity_total_count = project.activities.count()
    activities_limit = 200
    payload = {
        'schema_id': 'ai-sw-studio.bundle',
        'schema_version': '1.0',
        'exported_at_utc': datetime.now(timezone.utc).isoformat(),
        'activity_total_count': activity_total_count,
        'activities_truncated': activity_total_count > activities_limit,
        'project': {
            'id': project.pk,
            'title': redact_sensitive_text(project.title),
            'brief': redact_sensitive_text(project.brief),
            'status': project.status,
            'due_date': project.due_date.isoformat() if project.due_date else None,
            'owner': project.owner.get_username() if project.owner else None,
            'tags': list(project.tags.values_list('name', flat=True)),
            'created_at': project.created_at.isoformat(),
        },
        'requirements': [
            {
                'key': req.key,
                'version': req.version,
                'current_revision_number': (
                    req.current_revision.revision_number if req.current_revision else None
                ),
                'revisions': [
                    {
                        'revision_number': rev.revision_number,
                        'status': rev.status,
                        'content': redact_sensitive_text(rev.content),
                        'created_by': rev.created_by.get_username() if rev.created_by else None,
                        'created_at': rev.created_at.isoformat(),
                    }
                    for rev in req.revisions.all()
                ],
            }
            for req in project.requirements.select_related('current_revision').prefetch_related(
                'revisions__created_by'
            )
        ],
        'decisions': [
            {
                'id': d.pk,
                'requirement_key': d.requirement_revision.requirement.key,
                'requirement_revision_number': d.requirement_revision.revision_number,
                'title': redact_sensitive_text(d.title),
                'rationale': redact_sensitive_text(d.rationale),
                'version': d.version,
                'status': d.status,
                'superseded_by_id': d.superseded_by_id,
                'created_at': d.created_at.isoformat(),
            }
            for d in project.decisions.select_related('requirement_revision__requirement')
        ],
        'tasks': [
            {
                'id': t.pk,
                'title': redact_sensitive_text(t.title),
                'workflow_state': t.workflow_state,
                'version': t.version,
                'requirement_key': (
                    t.requirement_revision.requirement.key if t.requirement_revision_id else None
                ),
                'requirement_revision_number': (
                    t.requirement_revision.revision_number if t.requirement_revision_id else None
                ),
                'depends_on_ids': list(t.depends_on.values_list('id', flat=True)),
                'cases': [
                    {
                        'code': c.code,
                        'expected_outcome': redact_sensitive_text(c.expected_outcome),
                        'is_mandatory': c.is_mandatory,
                        'frozen_version': c.frozen_version,
                    }
                    for c in t.verification_cases.all()
                ],
            }
            for t in project.tasks.select_related('requirement_revision__requirement').prefetch_related(
                'verification_cases', 'depends_on'
            )
        ],
        'candidates': [
            {
                'candidate_id': c.candidate_id,
                'git_head': c.git_head,
                'declared_files': c.declared_files,
                'file_hashes': c.file_hashes,
                'digest': c.digest,
                'recorded_at': c.recorded_at.isoformat(),
            }
            for c in project.candidates.all()
        ],
        'evidence_records': [
            {
                'task': redact_sensitive_text(e.verification_case.task.title),
                'case_code': e.verification_case.code,
                'case_version': e.case_version,
                'candidate_id': e.candidate.candidate_id,
                'outcome': e.outcome,
                'exit_code': e.exit_code,
                'artifact_ref': redact_sensitive_text(e.artifact_ref),
                'recorded_by': e.recorded_by.get_username() if e.recorded_by else None,
                'recorded_at': e.recorded_at.isoformat(),
            }
            for e in EvidenceRecord.objects.filter(
                verification_case__task__project=project
            ).select_related('verification_case__task', 'candidate', 'recorded_by')
        ],
        'approvals': [
            {
                'task': a.task.title,
                'candidate_id': a.candidate.candidate_id,
                'decision': a.decision,
                'reason': redact_sensitive_text(a.reason),
                'actor': a.actor.get_username() if a.actor else None,
                'created_at': a.created_at.isoformat(),
            }
            for a in project.approvals.select_related('task', 'candidate', 'actor')
        ],
        'activities': [
            {
                'action': a.action,
                'summary': redact_sensitive_text(a.summary),
                'actor': a.actor.get_username() if a.actor else None,
                'created_at': a.created_at.isoformat(),
            }
            for a in project.activities.select_related('actor')[:200]
        ],
    }

    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    payload['payload_sha256'] = hashlib.sha256(canonical).hexdigest()

    encoded = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    if len(encoded) > MAX_EXPORT_BYTES:
        return ServiceResult('validation_error', message='Export exceeds 10 MB limit.')

    return ServiceResult('ok', payload=payload, message='Project exported.')


def _compute_bundle_sha256(bundle: dict) -> str:
    unsigned = {k: v for k, v in bundle.items() if k != 'payload_sha256'}
    canonical = json.dumps(unsigned, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(canonical).hexdigest()


def import_project_bundle(actor, bundle: dict) -> ServiceResult:
    """Atomically import a verified studio_bundle v1.0 dict into a new Project owned by actor."""
    if not is_authenticated(actor):
        return ServiceResult('denied', message='Authentication required to import a bundle.')
    if not isinstance(bundle, dict):
        return ServiceResult('validation_error', message='Bundle must be a JSON object.')
    if bundle.get('schema_id') != 'ai-sw-studio.bundle' or bundle.get('schema_version') != '1.0':
        return ServiceResult('validation_error', message='Unsupported bundle schema or version.')
    expected_sha = bundle.get('payload_sha256')
    if not expected_sha or _compute_bundle_sha256(bundle) != expected_sha:
        return ServiceResult('validation_error', message='Bundle integrity check failed (SHA-256 mismatch).')

    proj_data = bundle.get('project') or {}
    title = (proj_data.get('title') or '').strip()
    if not title:
        return ServiceResult('validation_error', message='Bundle project title is required.')

    due_date_raw = proj_data.get('due_date')
    due_date = datetime.fromisoformat(due_date_raw).date() if due_date_raw else None

    with transaction.atomic():
        project = Project.objects.create(
            title=title[:200],
            brief=proj_data.get('brief', ''),
            status=proj_data.get('status') or Project.Status.IDEA,
            due_date=due_date,
            owner=actor,
        )
        for tag_name in proj_data.get('tags') or []:
            clean_name = (tag_name or '').strip()
            if clean_name:
                tag, _ = Tag.objects.get_or_create(name=clean_name[:50])
                project.tags.add(tag)

        rev_map: dict[tuple[str, int], RequirementRevision] = {}
        for req_data in bundle.get('requirements') or []:
            req = Requirement.objects.create(
                project=project,
                key=req_data['key'],
                version=req_data.get('version', 0),
            )
            for rev_data in req_data.get('revisions') or []:
                rev = RequirementRevision.objects.create(
                    requirement=req,
                    revision_number=rev_data['revision_number'],
                    content=rev_data['content'],
                    status=rev_data.get('status', RequirementRevision.Status.DRAFT),
                    created_by=actor,
                )
                rev_map[(req.key, rev.revision_number)] = rev
            cur_num = req_data.get('current_revision_number')
            if cur_num is not None and (req.key, cur_num) in rev_map:
                Requirement.objects.filter(pk=req.pk).update(
                    current_revision=rev_map[(req.key, cur_num)]
                )

        adr_by_old_id: dict[int, ArchitectureDecision] = {}
        pending_superseded: list[tuple[ArchitectureDecision, int | None]] = []
        fallback_rev = next(iter(rev_map.values()), None)
        for d_data in bundle.get('decisions') or []:
            d_key = d_data.get('requirement_key')
            d_rev_num = d_data.get('requirement_revision_number')
            d_rev = (
                rev_map.get((d_key, d_rev_num))
                if d_key and d_rev_num is not None
                else fallback_rev
            )
            if d_rev is None:
                continue
            adr = ArchitectureDecision.objects.create(
                project=project,
                requirement_revision=d_rev,
                title=d_data['title'],
                rationale=d_data['rationale'],
                version=d_data.get('version', 1),
                status=ArchitectureDecision.Status.ACTIVE,
                created_by=actor,
            )
            if 'id' in d_data:
                adr_by_old_id[d_data['id']] = adr
            if d_data.get('status') == ArchitectureDecision.Status.SUPERSEDED:
                pending_superseded.append((adr, d_data.get('superseded_by_id')))

        for adr, old_sup_id in pending_superseded:
            replacement = adr_by_old_id.get(old_sup_id) if old_sup_id is not None else None
            if replacement is None or replacement.pk == adr.pk:
                transaction.set_rollback(True)
                return ServiceResult(
                    'validation_error',
                    message='Invalid superseded decision chain in bundle.',
                )
            ArchitectureDecision.objects.filter(pk=adr.pk).update(
                status=ArchitectureDecision.Status.SUPERSEDED,
                superseded_by=replacement,
            )

        task_by_old_id: dict[int, Task] = {}
        task_by_title: dict[str, Task] = {}
        case_map: dict[tuple[str, str], VerificationCase] = {}
        pending_deps: list[tuple[Task, list[int]]] = []

        for t_data in bundle.get('tasks') or []:
            req_key = t_data.get('requirement_key')
            rev_num = t_data.get('requirement_revision_number')
            linked_rev = rev_map.get((req_key, rev_num)) if req_key and rev_num is not None else None
            task = Task.objects.create(
                project=project,
                requirement_revision=linked_rev,
                title=t_data['title'],
                workflow_state=t_data.get('workflow_state', Task.WorkflowState.DRAFT),
                version=t_data.get('version', 1),
            )
            if 'id' in t_data:
                task_by_old_id[t_data['id']] = task
            task_by_title[task.title] = task
            if t_data.get('depends_on_ids'):
                pending_deps.append((task, list(t_data['depends_on_ids'])))
            for c_data in t_data.get('cases') or []:
                vc = VerificationCase.objects.create(
                    task=task,
                    code=c_data['code'],
                    expected_outcome=c_data['expected_outcome'],
                    is_mandatory=bool(c_data.get('is_mandatory', True)),
                    frozen_version=c_data.get('frozen_version', 1),
                )
                case_map[(task.title, vc.code)] = vc

        for task, old_dep_ids in pending_deps:
            for old_id in old_dep_ids:
                dep_task = task_by_old_id.get(old_id)
                if dep_task is not None and dep_task.pk != task.pk:
                    task.depends_on.add(dep_task)

        cand_map: dict[str, CandidateManifest] = {}
        for c_data in bundle.get('candidates') or []:
            file_hashes = c_data.get('file_hashes') or {}
            declared = c_data.get('declared_files') or list(file_hashes.keys())
            if any(_is_denied_relative_path(p) for p in list(declared) + list(file_hashes.keys())):
                transaction.set_rollback(True)
                return ServiceResult(
                    'validation_error',
                    message='Bundle candidate manifest contains denied path reference.',
                )
            cand = CandidateManifest.objects.create(
                project=project,
                candidate_id=c_data['candidate_id'],
                git_head=c_data.get('git_head', ''),
                declared_files=declared,
                file_hashes=file_hashes,
                digest=c_data['digest'],
                recorded_by=actor,
            )
            cand_map[cand.candidate_id] = cand

        for ev_data in bundle.get('evidence_records') or []:
            artifact_ref = ev_data.get('artifact_ref', '') or ''
            if artifact_ref and _is_denied_relative_path(artifact_ref):
                transaction.set_rollback(True)
                return ServiceResult(
                    'validation_error',
                    message='Bundle evidence record contains denied artifact_ref path.',
                )
            vc = case_map.get((ev_data.get('task', ''), ev_data.get('case_code', '')))
            cand = cand_map.get(ev_data.get('candidate_id', ''))
            if vc is not None and cand is not None:
                EvidenceRecord.objects.create(
                    verification_case=vc,
                    case_version=ev_data.get('case_version', vc.frozen_version),
                    requirement_revision=vc.task.requirement_revision,
                    candidate=cand,
                    outcome=ev_data['outcome'],
                    artifact_ref=artifact_ref,
                    exit_code=ev_data.get('exit_code'),
                    recorded_by=actor,
                )

        for ap_data in bundle.get('approvals') or []:
            ap_task = task_by_title.get(ap_data.get('task', ''))
            ap_cand = cand_map.get(ap_data.get('candidate_id', ''))
            ap_decision = ap_data.get('decision', '')
            if ap_decision not in ApprovalEvent.Decision.values:
                transaction.set_rollback(True)
                return ServiceResult('validation_error', message='Invalid approval decision in bundle.')
            if ap_task is not None and ap_cand is not None:
                ApprovalEvent.objects.create(
                    project=project,
                    task=ap_task,
                    candidate=ap_cand,
                    decision=ap_decision,
                    reason=ap_data.get('reason', ''),
                    actor=actor,
                )

        log_activity(
            project,
            ActivityLog.Action.CREATED,
            f"Imported studio_bundle v1.0 (sha256:{expected_sha[:12]})",
            actor=actor,
        )

    return ServiceResult('ok', payload=project, message=f"Imported project '{project.title}'.")
