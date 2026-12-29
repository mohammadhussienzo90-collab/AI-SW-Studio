"""Red V-Model TDD Tests for Gate G4 / I4-B Controlled Runner.

All tests are intentionally written BEFORE any app code (`projects/runner.py`)
exists, covering every single function, loop, guard, and edge case:
1. Deny-by-default command allowlist (unapproved executable, shell injection, denied args).
2. Isolated temp worktree/copy (live repo untouched even if command writes/deletes files).
3. Hard timeout & cancellation (clean termination, explicit status).
4. Runtime SECRET_KEY & credential pattern redaction on stdout and stderr.
5. Output byte cap & cost ceiling ($0.00 local-only by default).
6. Permissions & cross-project isolation (non-owner / wrong project denied).
7. Fake runner first producing CandidateManifest + EvidenceRecord + atomic ActivityLog.
"""

import importlib
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from .models import (
    ActivityLog,
    CandidateManifest,
    EvidenceRecord,
    Project,
    Requirement,
    Task,
    VerificationCase,
)
from .traceability import create_revision

User = get_user_model()


def _load_runner_module():
    return importlib.import_module('projects.runner')


class ControlledRunnerTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='runner_owner', password='test-password-123!')
        self.outsider = User.objects.create_user(username='runner_outsider', password='test-password-123!')
        self.project = Project.objects.create(
            title='Runner Studio Project',
            status=Project.Status.IN_PROGRESS,
            owner=self.owner,
        )
        self.req = Requirement.objects.create(project=self.project, key='REQ-R1', version=0)
        self.rev = create_revision(self.owner, self.project, self.req, 'Controlled runner spec').payload
        self.task = Task.objects.create(
            project=self.project,
            requirement_revision=self.rev,
            title='Run isolated verification',
        )
        self.case = VerificationCase.objects.create(
            task=self.task,
            code='TC-RUN-1',
            expected_outcome='Passes inside isolated copy',
            is_mandatory=True,
        )

    def test_01_runner_module_exists_with_required_interface(self):
        try:
            mod = _load_runner_module()
        except ModuleNotFoundError as exc:
            self.fail(f'Missing projects.runner module (Red TDD baseline): {exc}')
        for name in (
            'ALLOWED_ACTIONS',
            'MAX_OUTPUT_BYTES',
            'DEFAULT_TIMEOUT_SECONDS',
            'MAX_COST_USD',
            'run_controlled_action',
            'run_fake_verification',
        ):
            self.assertTrue(hasattr(mod, name), f'projects.runner missing required symbol: {name}')

    def test_02_deny_by_default_blocks_unapproved_commands_and_shell_injection(self):
        try:
            mod = _load_runner_module()
        except ModuleNotFoundError as exc:
            self.fail(f'Missing projects.runner module (Red TDD baseline): {exc}')

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'app.py').write_text('x = 1\n', encoding='utf-8')
            for bad_action in ('rm_rf', 'bash', 'powershell', 'python -c "import os"; whoami', ''):
                res = mod.run_controlled_action(
                    self.owner,
                    self.project,
                    action_id=bad_action,
                    source_root=root,
                    declared_files=['app.py'],
                )
                self.assertEqual(res.status, 'denied', f'Action {bad_action!r} must be denied by default')

    def test_03_cross_project_and_non_owner_denied(self):
        try:
            mod = _load_runner_module()
        except ModuleNotFoundError as exc:
            self.fail(f'Missing projects.runner module (Red TDD baseline): {exc}')

        other_proj = Project.objects.create(
            title='Other Owner Project',
            status=Project.Status.IDEA,
            owner=self.outsider,
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'app.py').write_text('x = 1\n', encoding='utf-8')
            res_outsider = mod.run_controlled_action(
                self.outsider,
                self.project,
                action_id='compileall_check',
                source_root=root,
                declared_files=['app.py'],
            )
            self.assertEqual(res_outsider.status, 'denied')

            res_cross = mod.run_fake_verification(
                self.owner,
                other_proj,
                self.case,
                source_root=root,
                declared_files=['app.py'],
                simulated_exit_code=0,
            )
            self.assertEqual(res_cross.status, 'denied')

    def test_04_isolated_worktree_never_modifies_live_source_root(self):
        try:
            mod = _load_runner_module()
        except ModuleNotFoundError as exc:
            self.fail(f'Missing projects.runner module (Red TDD baseline): {exc}')

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / 'mutate_me.py'
            target.write_text('ORIGINAL = True\n', encoding='utf-8')
            (root / '.env').write_text('DJANGO_SECRET_KEY=never_copy_me\n', encoding='utf-8')

            res = mod.run_controlled_action(
                self.owner,
                self.project,
                action_id='custom_test_probe',
                source_root=root,
                declared_files=['mutate_me.py'],
                _test_command=[
                    sys.executable,
                    '-c',
                    (
                        "from pathlib import Path; "
                        "assert not Path('.env').exists(), '.env leaked into sandbox!'; "
                        "Path('mutate_me.py').write_text('HACKED = True\\n', encoding='utf-8'); "
                        "print('probe ok')"
                    ),
                ],
            )
            self.assertEqual(res.status, 'ok')
            self.assertEqual(target.read_text(encoding='utf-8'), 'ORIGINAL = True\n')

    def test_05_timeout_and_external_cancellation_stop_cleanly(self):
        try:
            mod = _load_runner_module()
        except ModuleNotFoundError as exc:
            self.fail(f'Missing projects.runner module (Red TDD baseline): {exc}')

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'app.py').write_text('x = 1\n', encoding='utf-8')

            res_timeout = mod.run_controlled_action(
                self.owner,
                self.project,
                action_id='custom_test_probe',
                source_root=root,
                declared_files=['app.py'],
                timeout_seconds=0.3,
                _test_command=[sys.executable, '-c', 'import time; time.sleep(10)'],
            )
            self.assertEqual(res_timeout.status, 'blocked')
            self.assertIn('timeout', res_timeout.message.lower())

            cancel_ev = threading.Event()
            cancel_ev.set()
            res_cancel = mod.run_controlled_action(
                self.owner,
                self.project,
                action_id='custom_test_probe',
                source_root=root,
                declared_files=['app.py'],
                cancel_event=cancel_ev,
                _test_command=[sys.executable, '-c', 'print("must not run")'],
            )
            self.assertEqual(res_cancel.status, 'blocked')
            self.assertIn('cancel', res_cancel.message.lower())

    @override_settings(SECRET_KEY='runner-runtime-secret-never-leak-987654')
    def test_06_stdout_stderr_redact_secrets_and_enforce_output_and_cost_caps(self):
        try:
            mod = _load_runner_module()
        except ModuleNotFoundError as exc:
            self.fail(f'Missing projects.runner module (Red TDD baseline): {exc}')

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'app.py').write_text('x = 1\n', encoding='utf-8')

            res_cost = mod.run_controlled_action(
                self.owner,
                self.project,
                action_id='compileall_check',
                source_root=root,
                declared_files=['app.py'],
                estimated_cost_usd=1.00,
            )
            self.assertEqual(res_cost.status, 'blocked')
            self.assertIn('cost', res_cost.message.lower())

            # IEEE-754 NaN or negative cost / non-positive timeout must also be blocked cleanly
            res_nan_cost = mod.run_controlled_action(
                self.owner,
                self.project,
                action_id='compileall_check',
                source_root=root,
                declared_files=['app.py'],
                estimated_cost_usd=float('nan'),
            )
            self.assertEqual(res_nan_cost.status, 'blocked')

            res_bad_timeout = mod.run_controlled_action(
                self.owner,
                self.project,
                action_id='compileall_check',
                source_root=root,
                declared_files=['app.py'],
                timeout_seconds=0.0,
            )
            self.assertEqual(res_bad_timeout.status, 'validation_error')

            res = mod.run_controlled_action(
                self.owner,
                self.project,
                action_id='custom_test_probe',
                source_root=root,
                declared_files=['app.py'],
                _test_command=[
                    sys.executable,
                    '-c',
                    (
                        "import sys; "
                        "print('runner-runtime-secret-never-leak-987654 sk-1234567890abcdef'); "
                        "print('A' * 50000); "
                        "sys.stderr.write('api_key=leak999\\n')"
                    ),
                ],
            )
            self.assertEqual(res.status, 'ok')
            out = res.payload['stdout']
            err = res.payload['stderr']
            self.assertNotIn('runner-runtime-secret-never-leak-987654', out)
            self.assertNotIn('sk-1234567890abcdef', out)
            self.assertNotIn('leak999', err)
            self.assertIn('[REDACTED]', out)
            self.assertIn('[REDACTED]', err)
            self.assertLessEqual(len(out.encode('utf-8')), mod.MAX_OUTPUT_BYTES + 64)

    def test_07_fake_runner_records_candidate_evidence_and_atomic_activity_log(self):
        try:
            mod = _load_runner_module()
        except ModuleNotFoundError as exc:
            self.fail(f'Missing projects.runner module (Red TDD baseline): {exc}')

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'app.py').write_text('def ok(): return True\n', encoding='utf-8')

            res = mod.run_fake_verification(
                self.owner,
                self.project,
                self.case,
                source_root=root,
                declared_files=['app.py'],
                candidate_id='cand-fake-1',
                simulated_exit_code=0,
                simulated_output='Fake test passed with api_key=hidden123',
            )
            self.assertEqual(res.status, 'ok')
            self.assertTrue(
                CandidateManifest.objects.filter(project=self.project, candidate_id='cand-fake-1').exists()
            )
            ev = EvidenceRecord.objects.get(verification_case=self.case)
            self.assertEqual(ev.outcome, EvidenceRecord.Outcome.PASSED)
            self.assertEqual(ev.exit_code, 0)
            self.assertNotIn('hidden123', res.payload['stdout'])
            self.assertIn('[REDACTED]', res.payload['stdout'])
            self.assertTrue(
                ActivityLog.objects.filter(
                    project=self.project,
                    summary__icontains='cand-fake-1',
                ).exists()
            )
