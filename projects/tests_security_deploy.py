"""V-Model Red->Green Tests: D5-01 Deploy Auth Guard, System Check E001 & GAP-1 CLI Command."""

from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.checks import run_checks
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import CandidateManifest, Project

User = get_user_model()


class DeployAuthGuardAndCheckTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='sec_user', password='test-password-123!')
        self.project = Project.objects.create(
            title='Private Studio Project',
            brief='Sensitive internal brief.',
            status=Project.Status.IN_PROGRESS,
            owner=self.user,
        )

    @override_settings(DEBUG=False, ALLOWED_HOSTS=['testserver'])
    def test_anonymous_read_blocked_when_debug_false(self):
        for url in [
            reverse('projects:home'),
            reverse('projects:detail', args=[self.project.pk]),
            reverse('projects:template_list'),
        ]:
            resp = self.client.get(url)
            self.assertEqual(
                resp.status_code,
                302,
                msg=f'Expected anonymous GET {url} to redirect to login when DEBUG=False.',
            )
            self.assertIn(reverse('login'), resp['Location'])

        # Authenticated user still succeeds
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse('projects:home')).status_code, 200)

    @override_settings(DEBUG=False, ALLOW_ANONYMOUS_LOCAL_READ=True)
    def test_deploy_check_flags_anonymous_local_read_with_debug_false(self):
        errors = run_checks(include_deployment_checks=True)
        ids = {e.id for e in errors}
        self.assertIn(
            'projects.E001',
            ids,
            msg='Expected deploy check projects.E001 when DEBUG=False and ALLOW_ANONYMOUS_LOCAL_READ=True.',
        )


class RecordCandidateCommandTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='cli_owner', password='test-password-123!')
        self.project = Project.objects.create(
            title='CLI Manifest Project',
            status=Project.Status.IN_PROGRESS,
            owner=self.user,
        )

    def test_record_candidate_command_hashes_glob_files_and_skips_denied(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'pkg').mkdir()
            (root / 'pkg' / 'views.py').write_text('def ok(): return 1\n', encoding='utf-8')
            (root / 'pkg' / 'models.py').write_text('x = 2\n', encoding='utf-8')
            (root / '.env').write_text('DJANGO_SECRET_KEY=neverhash\n', encoding='utf-8')

            out = StringIO()
            call_command(
                'record_candidate',
                project_id=self.project.pk,
                candidate_id='cli-cand-01',
                actor=self.user.username,
                root=str(root),
                patterns=['pkg/*.py'],
                stdout=out,
            )
            manifest = CandidateManifest.objects.get(
                project=self.project, candidate_id='cli-cand-01'
            )
            self.assertEqual(manifest.declared_files, ['pkg/models.py', 'pkg/views.py'])
            self.assertIn('cli-cand-01', out.getvalue())
            self.assertIn(manifest.digest[:12], out.getvalue())
