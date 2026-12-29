from django.contrib import admin

from .models import (
    ActivityLog,
    ApprovalEvent,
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


class TaskInline(admin.TabularInline):
    model = Task
    extra = 0
    readonly_fields = ('workflow_state', 'version')


class _ImmutableAuditAdmin(admin.ModelAdmin):
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug')
    search_fields = ('name',)
    prepopulated_fields = {'slug': ('name',)}


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    actions = None
    list_display = ('title', 'status', 'due_date', 'owner', 'created_at')
    list_filter = ('status', 'due_date', 'tags', 'created_at')
    search_fields = ('title', 'brief')
    filter_horizontal = ('tags',)
    readonly_fields = ('created_at', 'previous_status')
    inlines = [TaskInline]

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ProjectTemplate)
class ProjectTemplateAdmin(admin.ModelAdmin):
    list_display = ('name', 'default_status', 'created_at')
    list_filter = ('default_status',)
    search_fields = ('name', 'description', 'default_brief')
    filter_horizontal = ('tags',)
    readonly_fields = ('created_at',)


@admin.register(ActivityLog)
class ActivityLogAdmin(_ImmutableAuditAdmin):
    list_display = ('project', 'action', 'actor', 'summary', 'created_at')
    list_filter = ('action', 'created_at')
    search_fields = ('project__title', 'summary', 'actor__username')
    readonly_fields = ('project', 'actor', 'action', 'summary', 'created_at')


@admin.register(Requirement)
class RequirementAdmin(admin.ModelAdmin):
    actions = None
    list_display = ('key', 'project', 'version', 'current_revision', 'created_at')
    list_filter = ('project',)
    search_fields = ('key', 'project__title')
    readonly_fields = ('version', 'current_revision', 'created_at')

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RequirementRevision)
class RequirementRevisionAdmin(_ImmutableAuditAdmin):
    list_display = ('requirement', 'revision_number', 'status', 'created_by', 'created_at')
    list_filter = ('status', 'created_at')
    search_fields = ('requirement__key', 'content')
    readonly_fields = ('requirement', 'revision_number', 'content', 'status', 'created_by', 'created_at')


@admin.register(ArchitectureDecision)
class ArchitectureDecisionAdmin(_ImmutableAuditAdmin):
    list_display = ('title', 'project', 'version', 'status', 'superseded_by', 'created_at')
    list_filter = ('status', 'created_at')
    search_fields = ('title', 'rationale', 'project__title')
    readonly_fields = (
        'project',
        'requirement_revision',
        'title',
        'rationale',
        'version',
        'status',
        'superseded_by',
        'created_by',
        'created_at',
    )


@admin.register(VerificationCase)
class VerificationCaseAdmin(admin.ModelAdmin):
    list_display = ('code', 'task', 'is_mandatory', 'frozen_version', 'created_at')
    list_filter = ('is_mandatory',)
    search_fields = ('code', 'expected_outcome', 'task__title')


@admin.register(CandidateManifest)
class CandidateManifestAdmin(admin.ModelAdmin):
    actions = None
    list_display = ('candidate_id', 'project', 'git_head', 'recorded_by', 'recorded_at')
    list_filter = ('project', 'recorded_at')
    search_fields = ('candidate_id', 'digest', 'project__title')
    readonly_fields = ('declared_files', 'file_hashes', 'digest', 'recorded_at')

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(EvidenceRecord)
class EvidenceRecordAdmin(_ImmutableAuditAdmin):
    list_display = ('verification_case', 'candidate', 'outcome', 'exit_code', 'recorded_by', 'recorded_at')
    list_filter = ('outcome', 'recorded_at')
    readonly_fields = (
        'verification_case',
        'case_version',
        'requirement_revision',
        'candidate',
        'outcome',
        'artifact_ref',
        'exit_code',
        'recorded_by',
        'recorded_at',
    )


@admin.register(ApprovalEvent)
class ApprovalEventAdmin(_ImmutableAuditAdmin):
    list_display = ('task', 'candidate', 'decision', 'actor', 'created_at')
    list_filter = ('decision', 'created_at')
    readonly_fields = ('project', 'task', 'candidate', 'decision', 'reason', 'actor', 'created_at')
