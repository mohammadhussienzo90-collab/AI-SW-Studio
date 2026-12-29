from django.conf import settings


def is_authenticated(user):
    return bool(user and user.is_authenticated)


def allow_anonymous_local_read():
    return bool(settings.DEBUG and getattr(settings, 'ALLOW_ANONYMOUS_LOCAL_READ', False))


def can_create_project(user):
    return is_authenticated(user) and (
        user.is_superuser or user.has_perm('projects.add_project')
    )


def can_edit_project(user, project):
    if not is_authenticated(user):
        return False
    if user.is_superuser or user.has_perm('projects.change_project'):
        return True
    return project.owner_id is not None and project.owner_id == user.id


def can_archive_project(user, project):
    if not is_authenticated(user):
        return False
    if (
        user.is_superuser
        or user.has_perm('projects.archive_project')
        or user.has_perm('projects.change_project')
    ):
        return True
    return project.owner_id is not None and project.owner_id == user.id


def can_manage_templates(user):
    return is_authenticated(user) and (
        user.is_superuser
        or user.has_perm('projects.manage_templates')
        or user.has_perm('projects.add_projecttemplate')
        or user.has_perm('projects.change_projecttemplate')
    )


def can_accept_as_founder(user):
    return is_authenticated(user) and (
        user.is_superuser or user.has_perm('projects.founder_accept')
    )
