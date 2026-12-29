from django.apps import AppConfig
from django.conf import settings
from django.core.checks import Error, Tags, register


@register(Tags.security, deploy=True)
def check_anonymous_local_read_disabled_in_production(app_configs, **kwargs):
    errors = []
    if not settings.DEBUG and getattr(settings, 'ALLOW_ANONYMOUS_LOCAL_READ', False):
        errors.append(
            Error(
                'ALLOW_ANONYMOUS_LOCAL_READ is enabled while DEBUG is False.',
                hint='Set ALLOW_ANONYMOUS_LOCAL_READ = False in non-debug/production settings.',
                id='projects.E001',
            )
        )
    return errors


class ProjectsConfig(AppConfig):
    name = 'projects'
