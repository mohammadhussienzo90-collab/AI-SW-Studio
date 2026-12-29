from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify


class Tag(models.Model):
    name = models.CharField(max_length=50, unique=True)
    slug = models.SlugField(max_length=60, unique=True, blank=True)

    class Meta:
        ordering = ['name']

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.name) or 'tag'
            candidate = base
            counter = 1
            while Tag.objects.exclude(pk=self.pk).filter(slug=candidate).exists():
                counter += 1
                candidate = f'{base}-{counter}'
            self.slug = candidate
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Project(models.Model):
    class Status(models.TextChoices):
        IDEA = 'idea', 'Idea'
        IN_PROGRESS = 'in_progress', 'In Progress'
        COMPLETED = 'completed', 'Completed'
        ARCHIVED = 'archived', 'Archived'

    title = models.CharField(max_length=200)
    brief = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.IDEA,
    )
    previous_status = models.CharField(
        max_length=20,
        choices=Status.choices,
        blank=True,
        default='',
    )
    due_date = models.DateField(null=True, blank=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name='projects')
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='owned_projects',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        permissions = [
            ('archive_project', 'Can archive or restore project'),
            ('founder_accept', 'Can accept requirement revisions or delivered tasks'),
        ]

    @property
    def is_active(self):
        return self.status not in {self.Status.COMPLETED, self.Status.ARCHIVED}

    @property
    def due_state(self):
        if not self.due_date or not self.is_active:
            return None
        today = timezone.localdate()
        if self.due_date < today:
            return 'overdue'
        if self.due_date <= today + timedelta(days=3):
            return 'due_soon'
        return 'scheduled'

    @property
    def is_overdue(self):
        return self.due_state == 'overdue'

    @property
    def is_due_soon(self):
        return self.due_state == 'due_soon'

    @property
    def is_archived(self):
        return self.status == self.Status.ARCHIVED

    def __str__(self):
        return self.title


class Task(models.Model):
    class WorkflowState(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        READY = 'ready', 'Ready'
        IN_PROGRESS = 'in_progress', 'In Progress'
        IN_REVIEW = 'in_review', 'In Review'
        ACCEPTED = 'accepted', 'Accepted'
        REWORK = 'rework', 'Rework'
        BLOCKED = 'blocked', 'Blocked'

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name='tasks',
    )
    requirement_revision = models.ForeignKey(
        'RequirementRevision',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='tasks',
    )
    title = models.CharField(max_length=200)
    workflow_state = models.CharField(
        max_length=20,
        choices=WorkflowState.choices,
        default=WorkflowState.DRAFT,
    )
    depends_on = models.ManyToManyField(
        'self',
        symmetrical=False,
        blank=True,
        related_name='blocking',
    )
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    @property
    def is_completed(self):
        return self.workflow_state == self.WorkflowState.ACCEPTED

    def __str__(self):
        return self.title


class ProjectTemplate(models.Model):
    name = models.CharField(max_length=120, unique=True)
    description = models.CharField(max_length=255, blank=True)
    default_brief = models.TextField(blank=True)
    default_status = models.CharField(
        max_length=20,
        choices=Project.Status.choices,
        default=Project.Status.IDEA,
    )
    starter_tasks = models.TextField(
        blank=True,
        help_text='Optional starter tasks, one per line.',
    )
    tags = models.ManyToManyField(Tag, blank=True, related_name='templates')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        permissions = [
            ('manage_templates', 'Can manage project templates'),
        ]

    def get_task_titles(self):
        return [line.strip() for line in self.starter_tasks.splitlines() if line.strip()]

    def __str__(self):
        return self.name


class ActivityLog(models.Model):
    class Action(models.TextChoices):
        CREATED = 'created', 'Created'
        UPDATED = 'updated', 'Updated'
        ARCHIVED = 'archived', 'Archived'
        RESTORED = 'restored', 'Restored'
        TASK_ADDED = 'task_added', 'Task Added'
        TASK_COMPLETED = 'task_completed', 'Task Completed'
        TASK_REOPENED = 'task_reopened', 'Task Reopened'
        TASK_DELETED = 'task_deleted', 'Task Deleted'

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name='activities',
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='project_activities',
    )
    action = models.CharField(max_length=30, choices=Action.choices)
    summary = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.project.title}: {self.get_action_display()}'


class Requirement(models.Model):
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name='requirements',
    )
    key = models.CharField(max_length=40)
    version = models.PositiveIntegerField(default=0)
    current_revision = models.ForeignKey(
        'RequirementRevision',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='current_for_requirements',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['key', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'key'],
                name='unique_requirement_key_per_project',
            ),
        ]

    def __str__(self):
        return f'{self.project.title} / {self.key}'


class RequirementRevisionQuerySet(models.QuerySet):
    _IMMUTABLE_FIELDS = frozenset(
        {'content', 'revision_number', 'requirement', 'requirement_id', 'created_by', 'created_by_id', 'created_at'}
    )

    def update(self, **kwargs):
        blocked = self._IMMUTABLE_FIELDS.intersection(kwargs)
        if blocked:
            raise ValidationError(
                'RequirementRevision records are immutable; create a new revision instead.'
            )
        return super().update(**kwargs)

    def delete(self):
        raise ValidationError('RequirementRevision history cannot be deleted.')


class RequirementRevision(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        ACCEPTED = 'accepted', 'Accepted'
        SUPERSEDED = 'superseded', 'Superseded'

    objects = RequirementRevisionQuerySet.as_manager()

    requirement = models.ForeignKey(
        Requirement,
        on_delete=models.CASCADE,
        related_name='revisions',
    )
    revision_number = models.PositiveIntegerField()
    content = models.TextField()
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_revisions',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-revision_number', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['requirement', 'revision_number'],
                name='unique_revision_number_per_requirement',
            ),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError(
                'RequirementRevision records are immutable; create a new revision instead.'
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('RequirementRevision history cannot be deleted.')

    def __str__(self):
        return f'{self.requirement.key} rev {self.revision_number} ({self.get_status_display()})'


class ArchitectureDecision(models.Model):
    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        SUPERSEDED = 'superseded', 'Superseded'

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name='decisions',
    )
    requirement_revision = models.ForeignKey(
        RequirementRevision,
        on_delete=models.PROTECT,
        related_name='decisions',
    )
    title = models.CharField(max_length=200)
    rationale = models.TextField()
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
    )
    superseded_by = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='supersedes',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_decisions',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.CheckConstraint(
                condition=~Q(status='superseded') | Q(superseded_by__isnull=False),
                name='superseded_decision_requires_replacement',
            ),
        ]

    def __str__(self):
        return f'{self.title} (v{self.version}, {self.get_status_display()})'


class VerificationCase(models.Model):
    task = models.ForeignKey(
        Task,
        on_delete=models.CASCADE,
        related_name='verification_cases',
    )
    code = models.CharField(max_length=20)
    description = models.TextField(blank=True)
    expected_outcome = models.TextField()
    is_mandatory = models.BooleanField(default=True)
    frozen_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['code', '-frozen_version', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['task', 'code', 'frozen_version'],
                name='unique_case_code_version_per_task',
            ),
        ]

    def __str__(self):
        return f'{self.task.title} / {self.code} v{self.frozen_version}'


class CandidateManifest(models.Model):
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name='candidates',
    )
    candidate_id = models.CharField(max_length=64)
    git_head = models.CharField(max_length=64, blank=True, default='')
    declared_files = models.JSONField(default=list)
    file_hashes = models.JSONField(default=dict)
    digest = models.CharField(max_length=64)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_candidates',
    )
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-recorded_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'candidate_id'],
                name='unique_candidate_id_per_project',
            ),
        ]

    def __str__(self):
        return f'{self.project.title} / {self.candidate_id}'


class EvidenceRecord(models.Model):
    class Outcome(models.TextChoices):
        NEVER_RUN = 'never_run', 'Never Run'
        RUNNING = 'running', 'Running'
        PASSED = 'passed', 'Passed'
        FAILED = 'failed', 'Failed'
        SKIPPED = 'skipped', 'Skipped'
        UNVERIFIED = 'unverified', 'Unverified'

    verification_case = models.ForeignKey(
        VerificationCase,
        on_delete=models.CASCADE,
        related_name='evidence_records',
    )
    case_version = models.PositiveIntegerField()
    requirement_revision = models.ForeignKey(
        RequirementRevision,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='evidence_records',
    )
    candidate = models.ForeignKey(
        CandidateManifest,
        on_delete=models.CASCADE,
        related_name='evidence_records',
    )
    outcome = models.CharField(
        max_length=20,
        choices=Outcome.choices,
        default=Outcome.NEVER_RUN,
    )
    artifact_ref = models.CharField(max_length=255, blank=True, default='')
    exit_code = models.IntegerField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_evidence',
    )
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-recorded_at', '-id']

    def __str__(self):
        return f'{self.verification_case.code} ({self.get_outcome_display()})'


class ApprovalEvent(models.Model):
    class Decision(models.TextChoices):
        ACCEPTED = 'accepted', 'Accepted'
        REWORK = 'rework', 'Rework'

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name='approvals',
    )
    task = models.ForeignKey(
        Task,
        on_delete=models.CASCADE,
        related_name='approvals',
    )
    candidate = models.ForeignKey(
        CandidateManifest,
        on_delete=models.PROTECT,
        related_name='approvals',
    )
    decision = models.CharField(max_length=20, choices=Decision.choices)
    reason = models.TextField(blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approval_events',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.task.title}: {self.get_decision_display()}'
