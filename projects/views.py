from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .forms import (
    ArchitectureDecisionForm,
    CandidateManifestForm,
    DecisionSupersedeForm,
    EvidenceRecordForm,
    ProjectForm,
    ProjectTemplateForm,
    RequirementCreateForm,
    RequirementRevisionForm,
    TaskForm,
    VerificationCaseForm,
)
from .evidence import (
    accept_task_delivery,
    build_editor_packet,
    evaluate_acceptance,
    export_project,
    record_candidate_manifest,
    record_evidence,
    request_task_rework,
    summarize_test_bar,
)
from .models import (
    ActivityLog,
    ArchitectureDecision,
    CandidateManifest,
    EvidenceRecord,
    Project,
    ProjectTemplate,
    Requirement,
    RequirementRevision,
    Tag,
    Task,
    VerificationCase,
)
from .permissions import (
    allow_anonymous_local_read,
    can_accept_as_founder,
    can_archive_project,
    can_create_project,
    can_edit_project,
    can_manage_templates,
)
from .traceability import (
    ALLOWED_TASK_TRANSITIONS,
    FOUNDER_ONLY_TASK_TARGETS,
    accept_revision,
    create_revision,
    record_decision,
    supersede_decision,
    transition_task,
)
from .services import (
    apply_template_tasks,
    archive_project,
    describe_project_changes,
    log_activity,
    restore_project,
    snapshot_project,
)

SORT_OPTIONS = {
    'newest': ('Newest first', ('-created_at', '-id')),
    'oldest': ('Oldest first', ('created_at', 'id')),
    'title': ('Title (A–Z)', ('title', 'id')),
    'due_soon': ('Due date (soonest)', (F('due_date').asc(nulls_last=True), '-created_at')),
}

STATUS_FILTERS = [
    ('all', 'All statuses'),
    ('active', 'Active (open)'),
    (Project.Status.IDEA, 'Idea'),
    (Project.Status.IN_PROGRESS, 'In Progress'),
    (Project.Status.COMPLETED, 'Completed'),
    (Project.Status.ARCHIVED, 'Archived'),
]


def _safe_redirect_target(request, fallback_url):
    target = request.POST.get('next') or request.GET.get('next')
    if target and url_has_allowed_host_and_scheme(
        url=target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return target
    return fallback_url


def _get_selected_template(request):
    raw_id = request.POST.get('template_id') or request.GET.get('template')
    if not raw_id:
        return None
    try:
        return ProjectTemplate.objects.prefetch_related('tags').get(pk=int(raw_id))
    except (ValueError, TypeError, ProjectTemplate.DoesNotExist):
        return None


def _handle_project_form(request, instance=None):
    is_edit = instance is not None
    selected_template = None if is_edit else _get_selected_template(request)

    if request.method == 'POST':
        before = snapshot_project(instance) if is_edit else None
        form = ProjectForm(request.POST, instance=instance)
        if form.is_valid():
            with transaction.atomic():
                project = form.save(commit=False)
                if not is_edit and request.user.is_authenticated:
                    project.owner = request.user
                project.save()
                form.save_m2m()
                # Ensure comma-separated new tags are saved and attached
                from .services import get_or_create_tags

                extra_tags = get_or_create_tags(form.cleaned_data.get('new_tags', ''))
                if extra_tags:
                    project.tags.add(*extra_tags)

                if is_edit:
                    after = snapshot_project(project)
                    summary = describe_project_changes(before, after)
                    if summary:
                        log_activity(
                            project,
                            ActivityLog.Action.UPDATED,
                            summary,
                            actor=request.user,
                        )
                    messages.success(request, f"Updated '{project.title}'.")
                else:
                    if selected_template:
                        log_activity(
                            project,
                            ActivityLog.Action.CREATED,
                            f"Created project from template '{selected_template.name}'",
                            actor=request.user,
                        )
                        apply_template_tasks(project, selected_template, actor=request.user)
                    else:
                        log_activity(
                            project,
                            ActivityLog.Action.CREATED,
                            'Created project',
                            actor=request.user,
                        )
                    messages.success(request, f"Created '{project.title}'.")

            return redirect('projects:home')
    else:
        initial = {}
        if selected_template:
            initial = {
                'brief': selected_template.default_brief,
                'status': selected_template.default_status,
                'tags': list(selected_template.tags.values_list('pk', flat=True)),
            }
        form = ProjectForm(instance=instance, initial=initial)

    return render(
        request,
        'projects/project_form.html',
        {
            'form': form,
            'is_edit': is_edit,
            'project': instance,
            'selected_template': selected_template,
            'templates': ProjectTemplate.objects.all() if not is_edit else [],
        },
    )


def _handle_template_form(request, instance=None):
    is_edit = instance is not None
    if request.method == 'POST':
        form = ProjectTemplateForm(request.POST, instance=instance)
        if form.is_valid():
            template = form.save()
            verb = 'Updated' if is_edit else 'Created'
            messages.success(request, f"{verb} template '{template.name}'.")
            return redirect('projects:template_list')
    else:
        form = ProjectTemplateForm(instance=instance)

    return render(
        request,
        'projects/template_form.html',
        {
            'form': form,
            'is_edit': is_edit,
            'template_obj': instance,
        },
    )


def _require_read_access_redirect(request):
    if request.user.is_authenticated or allow_anonymous_local_read():
        return None
    from django.contrib.auth.views import redirect_to_login

    return redirect_to_login(request.get_full_path())


def home(request):
    denied_redirect = _require_read_access_redirect(request)
    if denied_redirect is not None:
        return denied_redirect
    all_projects = Project.objects.all()
    counts = all_projects.aggregate(
        total=Count('id'),
        idea=Count('id', filter=Q(status=Project.Status.IDEA)),
        in_progress=Count('id', filter=Q(status=Project.Status.IN_PROGRESS)),
        completed=Count('id', filter=Q(status=Project.Status.COMPLETED)),
        archived=Count('id', filter=Q(status=Project.Status.ARCHIVED)),
    )

    today = timezone.localdate()
    soon_cutoff = today + timedelta(days=3)
    active_qs = all_projects.exclude(
        status__in=[Project.Status.COMPLETED, Project.Status.ARCHIVED]
    )
    overdue_projects = list(
        active_qs.filter(due_date__lt=today).order_by('due_date', 'title')
    )
    due_soon_projects = list(
        active_qs.filter(due_date__gte=today, due_date__lte=soon_cutoff).order_by(
            'due_date', 'title'
        )
    )

    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', 'all').strip() or 'all'
    tag_filter = request.GET.get('tag', '').strip()
    sort_key = request.GET.get('sort', 'newest').strip()
    if sort_key not in SORT_OPTIONS:
        sort_key = 'newest'

    valid_statuses = {choice[0] for choice in STATUS_FILTERS}
    if status_filter not in valid_statuses:
        status_filter = 'all'

    filtered = (
        all_projects.select_related('owner')
        .prefetch_related('tags', 'tasks', 'requirements', 'decisions')
    )
    if query:
        filtered = filtered.filter(
            Q(title__icontains=query) | Q(brief__icontains=query)
        )
    if status_filter == 'active':
        filtered = filtered.exclude(
            status__in=[Project.Status.COMPLETED, Project.Status.ARCHIVED]
        )
    elif status_filter != 'all':
        filtered = filtered.filter(status=status_filter)
    if tag_filter:
        filtered = filtered.filter(tags__slug=tag_filter)

    filtered = filtered.order_by(*SORT_OPTIONS[sort_key][1])

    project_items = []
    for project in filtered:
        tasks = list(project.tasks.all())
        reqs = list(project.requirements.all())
        adrs = list(project.decisions.all())
        project_items.append(
            {
                'project': project,
                'task_total': len(tasks),
                'task_done': sum(1 for task in tasks if task.is_completed),
                'req_total': len(reqs),
                'req_accepted': sum(1 for req in reqs if req.current_revision_id is not None),
                'adr_active': sum(1 for adr in adrs if adr.status == 'active'),
                'can_edit': can_edit_project(request.user, project),
                'can_archive': can_archive_project(request.user, project),
            }
        )

    recent_activities = ActivityLog.objects.select_related('project', 'actor')[:10]
    project_templates = ProjectTemplate.objects.prefetch_related('tags')[:6]
    tags = Tag.objects.all()

    return render(
        request,
        'projects/home.html',
        {
            'project_items': project_items,
            'counts': counts,
            'overdue_projects': overdue_projects,
            'due_soon_projects': due_soon_projects,
            'recent_activities': recent_activities,
            'project_templates': project_templates,
            'tags': tags,
            'query': query,
            'status_filter': status_filter,
            'tag_filter': tag_filter,
            'sort_key': sort_key,
            'status_filters': STATUS_FILTERS,
            'sort_options': [(k, v[0]) for k, v in SORT_OPTIONS.items()],
            'has_active_filters': bool(query or status_filter != 'all' or tag_filter),
            'can_create': can_create_project(request.user),
            'can_manage_templates': can_manage_templates(request.user),
        },
    )


def project_detail(request, pk):
    denied_redirect = _require_read_access_redirect(request)
    if denied_redirect is not None:
        return denied_redirect
    return _render_project_detail(request, pk)


def _render_project_detail(request, pk, conflict=None, status=200):
    project = get_object_or_404(
        Project.objects.select_related('owner').prefetch_related(
            'tags',
            'tasks__verification_cases',
            'tasks__requirement_revision__requirement',
        ),
        pk=pk,
    )
    tasks = list(project.tasks.all())
    task_done = sum(1 for task in tasks if task.is_completed)
    activities = list(project.activities.select_related('actor')[:50])
    requirements = list(
        project.requirements.select_related('current_revision').prefetch_related('revisions')
    )
    all_revisions = list(
        RequirementRevision.objects.filter(requirement__project=project)
        .select_related('requirement')
        .order_by('requirement__key', '-revision_number')
    )
    decisions = list(
        project.decisions.select_related('requirement_revision', 'superseded_by')
    )
    candidates = list(project.candidates.all()[:20])
    latest_candidate = candidates[0] if candidates else None
    can_edit = can_edit_project(request.user, project)
    can_archive = can_archive_project(request.user, project)
    can_accept = can_accept_as_founder(request.user)

    state_labels = dict(Task.WorkflowState.choices)
    task_items = []
    for task in tasks:
        allowed_next = [
            (target, state_labels[target])
            for target in sorted(ALLOWED_TASK_TRANSITIONS.get(task.workflow_state, set()))
            if target not in FOUNDER_ONLY_TASK_TARGETS
        ]
        gate = None
        if task.workflow_state == Task.WorkflowState.IN_REVIEW and latest_candidate is not None:
            gate = evaluate_acceptance(project, task, latest_candidate)
        task_items.append(
            {
                'task': task,
                'cases': list(task.verification_cases.all()),
                'allowed_next': allowed_next,
                'acceptance_gate': gate,
            }
        )

    return render(
        request,
        'projects/project_detail.html',
        {
            'project': project,
            'tasks': tasks,
            'task_items': task_items,
            'task_total': len(tasks),
            'task_done': task_done,
            'task_form': TaskForm() if can_edit else None,
            'revision_form': RequirementRevisionForm() if can_edit else None,
            'requirements': requirements,
            'all_revisions': all_revisions,
            'decisions': decisions,
            'candidates': candidates,
            'latest_candidate': latest_candidate,
            'evidence_outcomes': EvidenceRecord.Outcome.choices,
            'activities': activities,
            'can_edit': can_edit,
            'can_archive': can_archive,
            'can_accept': can_accept,
            'conflict': conflict,
            'test_bar': summarize_test_bar(project),
        },
        status=status,
    )


@login_required
@require_POST
def requirement_create(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        raise PermissionDenied('Not permitted to add requirements for this project.')
    form = RequirementCreateForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Requirement key is required.')
        return redirect('projects:detail', pk=project.pk)

    key = form.cleaned_data['key'].strip()
    initial_content = form.cleaned_data.get('content', '').strip()
    try:
        with transaction.atomic():
            req = Requirement.objects.create(project=project, key=key, version=0)
            if initial_content:
                rev_res = create_revision(request.user, project, req, initial_content)
                if rev_res.status != 'ok':
                    messages.error(request, rev_res.message)
                    return redirect('projects:detail', pk=project.pk)
            else:
                log_activity(
                    project,
                    ActivityLog.Action.UPDATED,
                    f'Created requirement {req.key}',
                    actor=request.user,
                )
    except IntegrityError:
        messages.error(request, f"Requirement '{key}' already exists for this project.")
        return redirect('projects:detail', pk=project.pk)

    messages.success(request, f"Created requirement '{req.key}'.")
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def requirement_revision_create(request, pk, req_pk):
    project = get_object_or_404(Project, pk=pk)
    requirement = get_object_or_404(Requirement, pk=req_pk, project=project)
    form = RequirementRevisionForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Revision content is required.')
        return redirect('projects:detail', pk=project.pk)

    result = create_revision(
        request.user,
        project,
        requirement,
        form.cleaned_data['content'],
    )
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status == 'ok':
        messages.success(request, result.message)
    else:
        messages.error(request, result.message)
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def requirement_revision_accept(request, pk, req_pk, rev_pk):
    project = get_object_or_404(Project, pk=pk)
    requirement = get_object_or_404(Requirement, pk=req_pk, project=project)
    revision = get_object_or_404(RequirementRevision, pk=rev_pk, requirement=requirement)
    try:
        expected_version = int(request.POST.get('expected_version', ''))
    except (ValueError, TypeError):
        messages.error(request, 'Missing or invalid expected version.')
        return redirect('projects:detail', pk=project.pk)

    result = accept_revision(
        request.user,
        project,
        revision,
        expected_version=expected_version,
    )
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status == 'conflict':
        # Re-render (not redirect) so the stale tab sees why nothing changed and keeps its draft.
        return _render_project_detail(
            request,
            project.pk,
            conflict={
                'kind': 'revision',
                'requirement_key': requirement.key,
                'expected_version': expected_version,
                'revision_number': revision.revision_number,
            },
            status=409,
        )
    if result.status == 'ok':
        messages.success(request, result.message)
    else:
        messages.error(request, result.message)
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def decision_create(request, pk):
    project = get_object_or_404(Project, pk=pk)
    form = ArchitectureDecisionForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Valid requirement revision, title, and rationale are required.')
        return redirect('projects:detail', pk=project.pk)

    revision = get_object_or_404(
        RequirementRevision,
        pk=form.cleaned_data['requirement_revision'],
        requirement__project=project,
    )
    result = record_decision(
        request.user,
        project,
        revision,
        form.cleaned_data['title'],
        form.cleaned_data['rationale'],
    )
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status == 'ok':
        messages.success(request, result.message)
    else:
        messages.error(request, result.message)
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def decision_supersede(request, pk, dec_pk):
    project = get_object_or_404(Project, pk=pk)
    decision = get_object_or_404(ArchitectureDecision, pk=dec_pk, project=project)
    form = DecisionSupersedeForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Valid revision, title, rationale, and expected version are required.')
        return redirect('projects:detail', pk=project.pk)

    revision = get_object_or_404(
        RequirementRevision,
        pk=form.cleaned_data['requirement_revision'],
        requirement__project=project,
    )
    result = supersede_decision(
        request.user,
        project,
        decision,
        revision,
        form.cleaned_data['title'],
        form.cleaned_data['rationale'],
        expected_version=form.cleaned_data['expected_version'],
    )
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status == 'conflict':
        return _render_project_detail(
            request,
            project.pk,
            conflict={
                'kind': 'adr',
                'requirement_key': f"ADR '{decision.title}'",
                'expected_version': form.cleaned_data['expected_version'],
                'revision_number': decision.version,
            },
            status=409,
        )
    if result.status == 'ok':
        messages.success(request, result.message)
    else:
        messages.error(request, result.message)
    return redirect('projects:detail', pk=project.pk)


@login_required
def project_create(request):
    if not can_create_project(request.user):
        raise PermissionDenied('You do not have permission to create projects.')
    return _handle_project_form(request)


@login_required
def project_edit(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        raise PermissionDenied('You do not have permission to edit this project.')
    return _handle_project_form(request, instance=project)


@login_required
@require_POST
def project_archive(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_archive_project(request.user, project):
        raise PermissionDenied('You do not have permission to archive this project.')
    if archive_project(project, actor=request.user):
        messages.success(request, f"Archived '{project.title}'.")
    else:
        messages.info(request, f"'{project.title}' is already archived.")
    return redirect(_safe_redirect_target(request, reverse('projects:home')))


@login_required
@require_POST
def project_restore(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_archive_project(request.user, project):
        raise PermissionDenied('You do not have permission to restore this project.')
    if restore_project(project, actor=request.user):
        messages.success(
            request, f"Restored '{project.title}' to {project.get_status_display()}."
        )
    else:
        messages.info(request, f"'{project.title}' is not archived.")
    return redirect(_safe_redirect_target(request, reverse('projects:home')))


@login_required
@require_POST
def task_add(request, pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        raise PermissionDenied('You do not have permission to modify tasks here.')
    form = TaskForm(request.POST)
    if form.is_valid():
        with transaction.atomic():
            task = form.save(commit=False)
            task.project = project
            raw_rev = request.POST.get('requirement_revision', '').strip()
            if raw_rev:
                try:
                    rev_obj = RequirementRevision.objects.get(
                        pk=int(raw_rev), requirement__project=project
                    )
                    task.requirement_revision = rev_obj
                except (ValueError, TypeError, RequirementRevision.DoesNotExist):
                    pass
            task.save()
            log_activity(
                project,
                ActivityLog.Action.TASK_ADDED,
                f"Added task '{task.title}'",
                actor=request.user,
            )
        messages.success(request, f"Added task '{task.title}'.")
    else:
        messages.error(request, 'Please enter a valid task title.')
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def task_toggle(request, pk, task_pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_accept_as_founder(request.user):
        raise PermissionDenied('Only the founder may accept or reopen tasks.')
    task = get_object_or_404(Task, pk=task_pk, project=project)
    if not task.is_completed:
        messages.error(
            request,
            'Acceptance blocked: tasks must be accepted via Founder Accept with mandatory verification cases and fresh passing evidence.',
        )
        return redirect('projects:detail', pk=project.pk)

    with transaction.atomic():
        Task.objects.filter(pk=task.pk).update(
            workflow_state=Task.WorkflowState.IN_PROGRESS,
            version=F('version') + 1,
        )
        task.refresh_from_db()
        log_activity(
            project,
            ActivityLog.Action.TASK_REOPENED,
            f"Reopened task '{task.title}'",
            actor=request.user,
        )
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def task_delete(request, pk, task_pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        raise PermissionDenied('You do not have permission to modify tasks here.')
    task = get_object_or_404(Task, pk=task_pk, project=project)
    title = task.title
    with transaction.atomic():
        task.delete()
        log_activity(
            project,
            ActivityLog.Action.TASK_DELETED,
            f"Deleted task '{title}'",
            actor=request.user,
        )
    messages.success(request, f"Deleted task '{title}'.")
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def task_transition(request, pk, task_pk):
    project = get_object_or_404(Project, pk=pk)
    task = get_object_or_404(Task, pk=task_pk, project=project)
    try:
        expected_version = int(request.POST.get('expected_version', ''))
    except (ValueError, TypeError):
        messages.error(request, 'Missing or invalid expected version.')
        return redirect('projects:detail', pk=project.pk)

    expected_state = request.POST.get('expected_state', '').strip()
    target_state = request.POST.get('target_state', '').strip()
    if target_state in FOUNDER_ONLY_TASK_TARGETS:
        if not can_accept_as_founder(request.user):
            raise PermissionDenied('Only the founder may accept or request rework on a task.')
        messages.error(
            request,
            'Use Founder Accept or Request Rework (with fresh candidate evidence) to decide tasks in review.',
        )
        return redirect('projects:detail', pk=project.pk)
    result = transition_task(
        request.user,
        project,
        task,
        expected_state,
        target_state,
        expected_version,
    )
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status == 'conflict':
        return _render_project_detail(
            request,
            project.pk,
            conflict={
                'kind': 'task',
                'requirement_key': f"Task '{task.title}'",
                'expected_version': expected_version,
                'revision_number': task.version,
            },
            status=409,
        )
    if result.status == 'ok':
        messages.success(request, result.message)
    else:
        messages.error(request, result.message)
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def case_create(request, pk, task_pk):
    project = get_object_or_404(Project, pk=pk)
    if not can_edit_project(request.user, project):
        raise PermissionDenied('Not permitted to add verification cases.')
    task = get_object_or_404(Task, pk=task_pk, project=project)
    form = VerificationCaseForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Verification case code and expected outcome are required.')
        return redirect('projects:detail', pk=project.pk)

    try:
        with transaction.atomic():
            case = VerificationCase.objects.create(
                task=task,
                code=form.cleaned_data['code'].strip(),
                expected_outcome=form.cleaned_data['expected_outcome'].strip(),
                description=form.cleaned_data.get('description', '').strip(),
                is_mandatory=bool(form.cleaned_data.get('is_mandatory', True)),
            )
            log_activity(
                project,
                ActivityLog.Action.UPDATED,
                f"Added verification case {case.code} to '{task.title}'",
                actor=request.user,
            )
    except IntegrityError:
        messages.error(request, 'A verification case with that code and version already exists.')
        return redirect('projects:detail', pk=project.pk)

    messages.success(request, f"Added verification case '{case.code}'.")
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def candidate_create(request, pk):
    project = get_object_or_404(Project, pk=pk)
    form = CandidateManifestForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Candidate ID and at least one relative file path are required.')
        return redirect('projects:detail', pk=project.pk)

    try:
        result = record_candidate_manifest(
            request.user,
            project,
            form.cleaned_data['candidate_id'],
            form.get_file_list(),
            git_head=form.cleaned_data.get('git_head', ''),
        )
    except IntegrityError:
        messages.error(request, 'That Candidate ID already exists for this project.')
        return redirect('projects:detail', pk=project.pk)

    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status == 'ok':
        messages.success(request, result.message)
    else:
        messages.error(request, result.message)
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def evidence_create(request, pk, case_pk):
    project = get_object_or_404(Project, pk=pk)
    case = get_object_or_404(VerificationCase, pk=case_pk, task__project=project)
    form = EvidenceRecordForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Valid candidate and outcome are required.')
        return redirect('projects:detail', pk=project.pk)

    candidate = get_object_or_404(
        CandidateManifest, pk=form.cleaned_data['candidate_id'], project=project
    )
    result = record_evidence(
        request.user,
        project,
        case,
        candidate,
        form.cleaned_data['outcome'],
        artifact_ref=form.cleaned_data.get('artifact_ref', ''),
        exit_code=form.cleaned_data.get('exit_code'),
    )
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status == 'ok':
        messages.success(request, result.message)
    else:
        messages.error(request, result.message)
    return redirect('projects:detail', pk=project.pk)


@login_required
def task_packet(request, pk, task_pk):
    project = get_object_or_404(Project, pk=pk)
    task = get_object_or_404(Task, pk=task_pk, project=project)
    raw_files = request.GET.get('files', '').strip()
    allowed_files = []
    if raw_files:
        for line in raw_files.splitlines():
            for part in line.split(','):
                clean = part.strip()
                if clean:
                    allowed_files.append(clean)
    result = build_editor_packet(
        request.user, project, task, allowed_files=allowed_files or None
    )
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    return render(
        request,
        'projects/editor_packet.html',
        {
            'project': project,
            'task': task,
            'packet': result.payload,
            'files_input': raw_files,
        },
    )


@login_required
@require_POST
def task_accept(request, pk, task_pk):
    project = get_object_or_404(Project, pk=pk)
    task = get_object_or_404(Task, pk=task_pk, project=project)
    try:
        candidate_pk = int(request.POST.get('candidate_id', ''))
    except (ValueError, TypeError):
        messages.error(request, 'Valid candidate manifest is required.')
        return redirect('projects:detail', pk=project.pk)
    candidate = get_object_or_404(CandidateManifest, pk=candidate_pk, project=project)
    try:
        expected_version = int(request.POST.get('expected_version', ''))
    except (ValueError, TypeError):
        messages.error(request, 'Invalid expected version.')
        return redirect('projects:detail', pk=project.pk)
    result = accept_task_delivery(
        request.user,
        project,
        task,
        candidate,
        request.POST.get('reason', ''),
        expected_version,
    )
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status == 'conflict':
        task.refresh_from_db()
        return _render_project_detail(
            request,
            project.pk,
            conflict={
                'kind': 'task',
                'requirement_key': f"Task '{task.title}'",
                'expected_version': expected_version,
                'revision_number': task.version,
            },
            status=409,
        )
    if result.status == 'ok':
        messages.success(request, result.message)
    else:
        messages.error(request, result.message)
    return redirect('projects:detail', pk=project.pk)


@login_required
@require_POST
def task_rework(request, pk, task_pk):
    project = get_object_or_404(Project, pk=pk)
    task = get_object_or_404(Task, pk=task_pk, project=project)
    try:
        candidate_pk = int(request.POST.get('candidate_id', ''))
    except (ValueError, TypeError):
        messages.error(request, 'Valid candidate manifest is required.')
        return redirect('projects:detail', pk=project.pk)
    candidate = get_object_or_404(CandidateManifest, pk=candidate_pk, project=project)
    try:
        expected_version = int(request.POST.get('expected_version', ''))
    except (ValueError, TypeError):
        messages.error(request, 'Invalid expected version.')
        return redirect('projects:detail', pk=project.pk)
    result = request_task_rework(
        request.user,
        project,
        task,
        candidate,
        request.POST.get('reason', ''),
        expected_version,
    )
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status == 'conflict':
        task.refresh_from_db()
        return _render_project_detail(
            request,
            project.pk,
            conflict={
                'kind': 'task',
                'requirement_key': f"Task '{task.title}'",
                'expected_version': expected_version,
                'revision_number': task.version,
            },
            status=409,
        )
    if result.status == 'ok':
        messages.success(request, result.message)
    else:
        messages.error(request, result.message)
    return redirect('projects:detail', pk=project.pk)


@login_required
def project_export(request, pk):
    project = get_object_or_404(Project, pk=pk)
    result = export_project(request.user, project)
    if result.status == 'denied':
        raise PermissionDenied(result.message)
    if result.status != 'ok':
        return JsonResponse({'error': result.message}, status=400)
    response = JsonResponse(result.payload, json_dumps_params={'ensure_ascii': False, 'indent': 2})
    response['Content-Disposition'] = f'attachment; filename="project-{project.pk}-export.json"'
    return response


def template_list(request):
    denied_redirect = _require_read_access_redirect(request)
    if denied_redirect is not None:
        return denied_redirect
    templates = ProjectTemplate.objects.prefetch_related('tags')
    return render(
        request,
        'projects/template_list.html',
        {
            'templates': templates,
            'can_create': can_create_project(request.user),
            'can_manage_templates': can_manage_templates(request.user),
        },
    )


@login_required
def template_create(request):
    if not can_manage_templates(request.user):
        raise PermissionDenied('You do not have permission to manage templates.')
    return _handle_template_form(request)


@login_required
def template_edit(request, pk):
    if not can_manage_templates(request.user):
        raise PermissionDenied('You do not have permission to manage templates.')
    template = get_object_or_404(ProjectTemplate, pk=pk)
    return _handle_template_form(request, instance=template)


@login_required
def template_delete(request, pk):
    if not can_manage_templates(request.user):
        raise PermissionDenied('You do not have permission to manage templates.')
    template = get_object_or_404(ProjectTemplate, pk=pk)
    if request.method == 'POST':
        name = template.name
        template.delete()
        messages.success(request, f"Deleted template '{name}'.")
        return redirect('projects:template_list')
    return render(
        request,
        'projects/template_confirm_delete.html',
        {'template_obj': template},
    )
