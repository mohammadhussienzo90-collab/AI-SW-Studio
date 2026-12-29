from django.db import transaction

from .models import ActivityLog, Project, Tag, Task


def log_activity(project, action, summary, actor=None):
    return ActivityLog.objects.create(
        project=project,
        actor=actor if (actor and actor.is_authenticated) else None,
        action=action,
        summary=summary[:255],
    )


def parse_tag_names(raw_text):
    if not raw_text:
        return []
    seen = set()
    names = []
    for part in raw_text.split(','):
        name = part.strip()
        if not name:
            continue
        key = name.casefold()
        if key not in seen:
            seen.add(key)
            names.append(name)
    return names


def get_or_create_tags(raw_text):
    tags = []
    for name in parse_tag_names(raw_text):
        existing = Tag.objects.filter(name__iexact=name).first()
        if existing:
            tags.append(existing)
        else:
            tags.append(Tag.objects.create(name=name))
    return tags


def snapshot_project(project):
    return {
        'title': project.title,
        'brief': project.brief,
        'status': project.status,
        'status_label': project.get_status_display(),
        'due_date': project.due_date,
        'tags': sorted(project.tags.values_list('name', flat=True)),
    }


def describe_project_changes(before, after):
    changes = []
    if before['title'] != after['title']:
        changes.append(f"Title changed to '{after['title']}'")
    if before['brief'] != after['brief']:
        changes.append('Brief updated')
    if before['status'] != after['status']:
        changes.append(
            f"Status changed from {before['status_label']} to {after['status_label']}"
        )
    if before['due_date'] != after['due_date']:
        if after['due_date'] is None:
            changes.append('Due date cleared')
        else:
            changes.append(f"Due date set to {after['due_date'].isoformat()}")
    if before['tags'] != after['tags']:
        tag_text = ', '.join(after['tags']) if after['tags'] else 'none'
        changes.append(f'Tags set to {tag_text}')
    return '; '.join(changes)


def apply_template_tasks(project, template, actor=None):
    with transaction.atomic():
        created = []
        for task_title in template.get_task_titles():
            task = Task.objects.create(project=project, title=task_title)
            created.append(task)
        if created:
            count = len(created)
            noun = 'task' if count == 1 else 'tasks'
            log_activity(
                project,
                ActivityLog.Action.TASK_ADDED,
                f"Added {count} starter {noun} from template '{template.name}'",
                actor=actor,
            )
    return created


def archive_project(project, actor=None):
    if project.status == Project.Status.ARCHIVED:
        return False
    previous_label = project.get_status_display()
    with transaction.atomic():
        project.previous_status = project.status
        project.status = Project.Status.ARCHIVED
        project.save(update_fields=['previous_status', 'status'])
        log_activity(
            project,
            ActivityLog.Action.ARCHIVED,
            f'Archived project (previous status: {previous_label})',
            actor=actor,
        )
    return True


def restore_project(project, actor=None):
    if project.status != Project.Status.ARCHIVED:
        return False
    target_status = project.previous_status or Project.Status.IDEA
    if target_status == Project.Status.ARCHIVED:
        target_status = Project.Status.IDEA
    with transaction.atomic():
        project.status = target_status
        project.previous_status = ''
        project.save(update_fields=['previous_status', 'status'])
        log_activity(
            project,
            ActivityLog.Action.RESTORED,
            f'Restored project to {project.get_status_display()}',
            actor=actor,
        )
    return True
