"""Domain services for Gate G1 (Requirements, Revisions & Architecture Decisions).

All mutating operations enforce server-side permissions, project scoping, atomic
conditional version checks (for SQLite concurrency safety), and same-transaction
audit logging.
"""

from dataclasses import dataclass, field
from typing import Callable, Literal

from django.db import IntegrityError, transaction
from django.db.models import F, Max

from .models import (
    ActivityLog,
    ArchitectureDecision,
    Project,
    Requirement,
    RequirementRevision,
    Task,
)
from .permissions import can_accept_as_founder, can_edit_project
from .services import log_activity

ResultStatus = Literal['ok', 'conflict', 'denied', 'validation_error', 'blocked', 'not_found']


@dataclass(frozen=True)
class ServiceResult:
    status: ResultStatus
    payload: object | None = None
    message: str = ''
    field_errors: dict[str, list[str]] = field(default_factory=dict)


def create_revision(actor, project: Project, requirement: Requirement, content: str) -> ServiceResult:
    if requirement.project_id != project.id or not can_edit_project(actor, project):
        return ServiceResult('denied', message='Not permitted to draft revisions for this project.')

    cleaned = (content or '').strip()
    if not cleaned:
        return ServiceResult(
            'validation_error',
            message='Revision content is required.',
            field_errors={'content': ['This field is required.']},
        )

    try:
        with transaction.atomic():
            max_num = (
                RequirementRevision.objects.filter(requirement=requirement).aggregate(
                    max_n=Max('revision_number')
                )['max_n']
                or 0
            )
            revision = RequirementRevision.objects.create(
                requirement=requirement,
                revision_number=max_num + 1,
                content=cleaned,
                status=RequirementRevision.Status.DRAFT,
                created_by=actor,
            )
            log_activity(
                project,
                ActivityLog.Action.UPDATED,
                f'Drafted {requirement.key} rev {revision.revision_number}',
                actor=actor,
            )
    except IntegrityError:
        return ServiceResult(
            'conflict',
            message=(
                'Another draft revision was created concurrently for this requirement. '
                'Please retry; your draft text was not lost.'
            ),
        )

    return ServiceResult('ok', payload=revision, message=f'Created draft rev {revision.revision_number}.')


def accept_revision(
    actor,
    project: Project,
    revision: RequirementRevision,
    expected_version: int,
    on_accepted: Callable[[RequirementRevision], None] | None = None,
) -> ServiceResult:
    requirement = revision.requirement
    if requirement.project_id != project.id or not can_accept_as_founder(actor):
        return ServiceResult('denied', message='Only the founder may accept requirement revisions.')

    with transaction.atomic():
        # Check optimistic version lock FIRST so stale duplicate submissions return 409 Conflict (T1).
        req_row = (
            Requirement.objects.filter(pk=requirement.pk, project=project)
            .values('version', 'current_revision_id')
            .first()
        )
        if req_row is None or req_row['version'] != expected_version:
            return ServiceResult(
                'conflict',
                message=(
                    f'Expected version {expected_version}, but the requirement changed. '
                    'Nothing was updated; your draft is retained.'
                ),
            )
        previous_id = req_row['current_revision_id']
        # M1: Only draft revisions may be accepted when expected_version matches current version.
        rev_status = (
            RequirementRevision.objects.filter(pk=revision.pk, requirement=requirement)
            .values_list('status', flat=True)
            .first()
        )
        if rev_status != RequirementRevision.Status.DRAFT:
            return ServiceResult(
                'validation_error',
                message=(
                    f'Only draft revisions can be accepted '
                    f'(rev {revision.revision_number} is {rev_status}).'
                ),
            )
        updated = Requirement.objects.filter(
            pk=requirement.pk,
            project=project,
            version=expected_version,
        ).update(
            current_revision=revision,
            version=F('version') + 1,
        )
        if updated == 0:
            return ServiceResult(
                'conflict',
                message=(
                    f'Expected version {expected_version}, but the requirement changed. '
                    'Nothing was updated; your draft is retained.'
                ),
            )

        if previous_id and previous_id != revision.pk:
            RequirementRevision.objects.filter(pk=previous_id).update(
                status=RequirementRevision.Status.SUPERSEDED
            )
        RequirementRevision.objects.filter(pk=revision.pk).update(
            status=RequirementRevision.Status.ACCEPTED
        )

        log_activity(
            project,
            ActivityLog.Action.UPDATED,
            f'Accepted {requirement.key} rev {revision.revision_number} (v{expected_version + 1})',
            actor=actor,
        )

        if on_accepted is not None:
            transaction.on_commit(lambda: on_accepted(revision))

    revision.refresh_from_db()
    return ServiceResult('ok', payload=revision, message=f'Accepted {requirement.key} rev {revision.revision_number}.')


def record_decision(
    actor,
    project: Project,
    revision: RequirementRevision,
    title: str,
    rationale: str,
) -> ServiceResult:
    if revision.requirement.project_id != project.id or not can_edit_project(actor, project):
        return ServiceResult('denied', message='Not permitted to record decisions for this project.')

    clean_title = (title or '').strip()
    clean_rationale = (rationale or '').strip()
    errors = {}
    if not clean_title:
        errors['title'] = ['This field is required.']
    if not clean_rationale:
        errors['rationale'] = ['This field is required.']
    if errors:
        return ServiceResult('validation_error', message='Title and rationale are required.', field_errors=errors)

    with transaction.atomic():
        decision = ArchitectureDecision.objects.create(
            project=project,
            requirement_revision=revision,
            title=clean_title,
            rationale=clean_rationale,
            version=1,
            status=ArchitectureDecision.Status.ACTIVE,
            created_by=actor,
        )
        log_activity(
            project,
            ActivityLog.Action.UPDATED,
            f"Recorded ADR '{decision.title}' (v1)",
            actor=actor,
        )

    return ServiceResult('ok', payload=decision, message=f"Recorded ADR '{decision.title}'.")


def supersede_decision(
    actor,
    project: Project,
    decision: ArchitectureDecision,
    revision: RequirementRevision,
    title: str,
    rationale: str,
    expected_version: int,
) -> ServiceResult:
    if (
        decision.project_id != project.id
        or revision.requirement.project_id != project.id
        or not can_edit_project(actor, project)
    ):
        return ServiceResult('denied', message='Not permitted to supersede this decision.')

    clean_title = (title or '').strip()
    clean_rationale = (rationale or '').strip()
    errors = {}
    if not clean_title:
        errors['title'] = ['This field is required.']
    if not clean_rationale:
        errors['rationale'] = ['This field is required.']
    if errors:
        return ServiceResult('validation_error', message='Title and rationale are required.', field_errors=errors)

    with transaction.atomic():
        new_decision = ArchitectureDecision.objects.create(
            project=project,
            requirement_revision=revision,
            title=clean_title,
            rationale=clean_rationale,
            version=expected_version + 1,
            status=ArchitectureDecision.Status.ACTIVE,
            created_by=actor,
        )
        updated = ArchitectureDecision.objects.filter(
            pk=decision.pk,
            project=project,
            version=expected_version,
            status=ArchitectureDecision.Status.ACTIVE,
        ).update(
            status=ArchitectureDecision.Status.SUPERSEDED,
            superseded_by=new_decision,
        )
        if updated == 0:
            # Roll back new_decision by raising? Better: mark rollback explicitly.
            transaction.set_rollback(True)
            return ServiceResult(
                'conflict',
                message=(
                    f'Expected decision version {expected_version}, but it is already '
                    'changed or superseded. Nothing was updated.'
                ),
            )

        log_activity(
            project,
            ActivityLog.Action.UPDATED,
            f"Superseded ADR '{decision.title}' with '{new_decision.title}' (v{new_decision.version})",
            actor=actor,
        )

    return ServiceResult('ok', payload=new_decision, message=f"Superseded '{decision.title}'.")


ALLOWED_TASK_TRANSITIONS: dict[str, set[str]] = {
    Task.WorkflowState.DRAFT: {Task.WorkflowState.READY, Task.WorkflowState.BLOCKED},
    Task.WorkflowState.READY: {Task.WorkflowState.IN_PROGRESS, Task.WorkflowState.BLOCKED},
    Task.WorkflowState.IN_PROGRESS: {Task.WorkflowState.IN_REVIEW, Task.WorkflowState.BLOCKED},
    Task.WorkflowState.IN_REVIEW: {Task.WorkflowState.ACCEPTED, Task.WorkflowState.REWORK},
    Task.WorkflowState.REWORK: {Task.WorkflowState.IN_PROGRESS, Task.WorkflowState.BLOCKED},
    Task.WorkflowState.BLOCKED: {Task.WorkflowState.DRAFT, Task.WorkflowState.READY},
    Task.WorkflowState.ACCEPTED: set(),
}

FOUNDER_ONLY_TASK_TARGETS = {
    Task.WorkflowState.ACCEPTED,
    Task.WorkflowState.REWORK,
}

DEPENDENCY_GATED_TARGETS = {
    Task.WorkflowState.IN_PROGRESS,
    Task.WorkflowState.IN_REVIEW,
    Task.WorkflowState.ACCEPTED,
}


def add_task_dependency(actor, project: Project, task: Task, dependency: Task) -> ServiceResult:
    if (
        task.project_id != project.id
        or dependency.project_id != project.id
        or not can_edit_project(actor, project)
    ):
        return ServiceResult('denied', message='Not permitted to link dependencies across projects.')
    if task.pk == dependency.pk:
        return ServiceResult(
            'validation_error',
            message='A task cannot depend on itself.',
            field_errors={'depends_on': ['A task cannot depend on itself.']},
        )
    with transaction.atomic():
        # m6: Reject direct or indirect dependency cycles (check if `task` is reachable from `dependency`).
        seen = {dependency.pk}
        frontier = [dependency.pk]
        while frontier:
            cur_id = frontier.pop()
            for next_id in Task.objects.filter(pk=cur_id, project=project).values_list(
                'depends_on__id', flat=True
            ):
                if next_id is None:
                    continue
                if next_id == task.pk:
                    return ServiceResult(
                        'validation_error',
                        message='Cannot add dependency: it would create a circular dependency.',
                        field_errors={'depends_on': ['Circular dependency is not allowed.']},
                    )
                if next_id not in seen:
                    seen.add(next_id)
                    frontier.append(next_id)

        task.depends_on.add(dependency)
        log_activity(
            project,
            ActivityLog.Action.UPDATED,
            f"Linked dependency '{dependency.title}' to task '{task.title}'",
            actor=actor,
        )
    return ServiceResult('ok', payload=task, message='Dependency linked.')


def transition_task(
    actor,
    project: Project,
    task: Task,
    expected_state: str,
    target_state: str,
    expected_version: int,
) -> ServiceResult:
    if task.project_id != project.id:
        return ServiceResult('denied', message='Task does not belong to this project.')

    if target_state in FOUNDER_ONLY_TASK_TARGETS:
        if not can_accept_as_founder(actor):
            return ServiceResult(
                'denied', message='Only the founder may accept or request rework on a task.'
            )
    elif not can_edit_project(actor, project):
        return ServiceResult('denied', message='Not permitted to transition tasks for this project.')

    allowed = ALLOWED_TASK_TRANSITIONS.get(expected_state)
    if allowed is None or target_state not in allowed:
        return ServiceResult(
            'validation_error',
            message=f"Transition '{expected_state}' -> '{target_state}' is not allowed.",
            field_errors={'workflow_state': [f"Cannot transition from {expected_state} to {target_state}."]},
        )

    with transaction.atomic():
        if target_state in DEPENDENCY_GATED_TARGETS:
            unmet = task.depends_on.exclude(workflow_state=Task.WorkflowState.ACCEPTED).exists()
            if unmet:
                return ServiceResult(
                    'blocked',
                    message='Cannot advance task while one or more dependencies are not accepted.',
                )

        updated = Task.objects.filter(
            pk=task.pk,
            project=project,
            workflow_state=expected_state,
            version=expected_version,
        ).update(
            workflow_state=target_state,
            version=F('version') + 1,
        )
        if updated == 0:
            return ServiceResult(
                'conflict',
                message=(
                    f'Expected state {expected_state} (v{expected_version}), '
                    'but the task changed. Nothing was updated.'
                ),
            )
        log_activity(
            project,
            ActivityLog.Action.UPDATED,
            f"Task '{task.title}' moved {expected_state} -> {target_state} (v{expected_version + 1})",
            actor=actor,
        )

    task.refresh_from_db()
    return ServiceResult('ok', payload=task, message=f"Task moved to {task.get_workflow_state_display()}.")
