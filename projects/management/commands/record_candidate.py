"""Read-only manifest hashing CLI command (GAP-1 / D4-02).

Hashes declared relative paths (or glob patterns) inside the workspace into a
CandidateManifest record while skipping symlinks and ADR-005 denied paths.
"""

from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from projects.evidence import _is_denied_relative_path, record_candidate_manifest
from projects.models import Project

DEFAULT_PATTERNS = [
    'projects/*.py',
    'projects/templates/**/*.html',
    'config/*.py',
]


class Command(BaseCommand):
    help = 'Hash declared workspace files into a CandidateManifest for a project.'

    def add_arguments(self, parser):
        parser.add_argument('--project-id', type=int, required=True)
        parser.add_argument('--candidate-id', type=str, required=True)
        parser.add_argument('--actor', type=str, required=True, help='Username recording the candidate')
        parser.add_argument('--root', type=str, default=str(settings.BASE_DIR))
        parser.add_argument('--git-head', type=str, default='')
        parser.add_argument('--patterns', nargs='*', default=DEFAULT_PATTERNS)

    def handle(self, *args, **options):
        User = get_user_model()
        try:
            actor = User.objects.get(username=options['actor'])
        except User.DoesNotExist as exc:
            raise CommandError(f"Actor user not found: {options['actor']}") from exc

        try:
            project = Project.objects.get(pk=options['project_id'])
        except Project.DoesNotExist as exc:
            raise CommandError(f"Project not found: {options['project_id']}") from exc

        root = Path(options['root']).resolve()
        matched = set()
        for pattern in options['patterns']:
            for path in root.glob(pattern):
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    rel = path.relative_to(root).as_posix()
                except ValueError:
                    continue
                if _is_denied_relative_path(rel):
                    continue
                matched.add(rel)

        result = record_candidate_manifest(
            actor,
            project,
            options['candidate_id'],
            sorted(matched),
            repo_root=root,
            git_head=options['git_head'],
        )
        if result.status != 'ok':
            raise CommandError(result.message)

        manifest = result.payload
        self.stdout.write(
            f"Recorded {manifest.candidate_id} ({len(manifest.declared_files)} files) "
            f"digest={manifest.digest}"
        )
