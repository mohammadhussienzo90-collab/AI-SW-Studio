"""I2-02 & I2-03 Red->Green Tests: Manual Editor Packet, Manifest Freshness, Evidence & Acceptance.

Covers:
- T7: File edit or case version bump makes evidence STALE and blocks acceptance; fresh pass restores eligibility
- TH-1: Path traversal, denied files (.env), and symlink escape rejected in record_candidate_manifest
- TH-4: Packet preview/export redacts runtime SECRET_KEY, credential patterns, and denied paths
- GAP-3: Founder-only accept_task_delivery (no override on blocked evidence) & request_task_rework
"""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings

from .evidence import (
    accept_task_delivery,
    build_editor_packet,
    evaluate_acceptance,
    record_candidate_manifest,
    record_evidence,
    request_task_rework,
)
from .models import (
    ApprovalEvent,
    CandidateManifest,
    EvidenceRecord,
    Project,
    Requirement,
    Task,
    VerificationCase,
)
from .traceability import accept_revision, create_revision, record_decision, transition_task

User = get_user_model()


def _make_user(username, *, founder=False, superuser=False):
    user = User.objects.create_user(
        username=username, password='test-password-123!', is_superuser=superuser
    )
    if founder:
        perm = Permission.objects.get(
            content_type__app_label='projects', codename='founder_accept'
        )
        user.user_permissions.add(perm)
    return user


class EvidenceFreshnessAndHandoffTests(TestCase):
    def setUp(self):
        self.owner = _make_user('ev_owner')
        self.founder = _make_user('ev_founder', founder=True, superuser=True)
        self.project = Project.objects.create(
            title='Studio Evidence',
            brief='Verify freshness and handoff.',
            status=Project.Status.IN_PROGRESS,
            owner=self.owner,
        )
        self.req = Requirement.objects.create(project=self.project, key='REQ-01', version=0)
        self.rev = create_revision(self.owner, self.project, self.req, 'Must verify hashes').payload
        accept_revision(self.founder, self.project, self.rev, expected_version=0)
        self.task = Task.objects.create(
            project=self.project,
            requirement_revision=self.rev,
            title='Implement manifest check',
        )
        # Move task to in_review
        transition_task(self.owner, self.project, self.task, 'draft', 'ready', 1)
        transition_task(self.owner, self.project, self.task, 'ready', 'in_progress', 2)
        transition_task(self.owner, self.project, self.task, 'in_progress', 'in_review', 3)
        self.task.refresh_from_db()

    def test_t7_stale_file_or_missing_or_skipped_case_blocks_even_superuser_founder(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            code_file = root / 'app.py'
            code_file.write_text('x = 1\n', encoding='utf-8')

            # Empty mandatory case set must block acceptance
            cand1 = record_candidate_manifest(
                self.owner, self.project, 'cand-001', ['app.py'], repo_root=root
            ).payload
            empty_eval = evaluate_acceptance(self.project, self.task, cand1, repo_root=root)
            self.assertEqual(empty_eval.status, 'blocked')

            c1 = VerificationCase.objects.create(
                task=self.task, code='C1', expected_outcome='Passes', is_mandatory=True, frozen_version=1
            )
            c2 = VerificationCase.objects.create(
                task=self.task, code='C2', expected_outcome='Passes', is_mandatory=True, frozen_version=1
            )

            # C1 passed, C2 skipped -> blocked
            record_evidence(self.owner, self.project, c1, cand1, EvidenceRecord.Outcome.PASSED, exit_code=0)
            record_evidence(self.owner, self.project, c2, cand1, EvidenceRecord.Outcome.SKIPPED)
            self.assertEqual(
                evaluate_acceptance(self.project, self.task, cand1, repo_root=root).status,
                'blocked',
            )

            # C2 passes on same candidate -> supersedes prior skipped while keeping history
            record_evidence(self.owner, self.project, c2, cand1, EvidenceRecord.Outcome.PASSED, exit_code=0)
            self.assertEqual(
                evaluate_acceptance(self.project, self.task, cand1, repo_root=root).status,
                'ok',
            )
            self.assertEqual(EvidenceRecord.objects.filter(verification_case=c2).count(), 2)

            # Edit relevant file -> manifest becomes STALE -> blocks even superuser founder!
            code_file.write_text('x = 2\n', encoding='utf-8')
            stale_eval = evaluate_acceptance(self.project, self.task, cand1, repo_root=root)
            self.assertEqual(stale_eval.status, 'blocked')
            self.assertIn('STALE', stale_eval.message)

            blocked_accept = accept_task_delivery(
                self.founder, self.project, self.task, cand1, 'Trying to force accept', 4, repo_root=root
            )
            self.assertEqual(blocked_accept.status, 'blocked')
            self.assertEqual(ApprovalEvent.objects.count(), 0)

            # Re-record fresh candidate + fresh passing results -> founder accept succeeds
            cand2 = record_candidate_manifest(
                self.owner, self.project, 'cand-002', ['app.py'], repo_root=root
            ).payload
            record_evidence(self.owner, self.project, c1, cand2, EvidenceRecord.Outcome.PASSED, exit_code=0)
            record_evidence(self.owner, self.project, c2, cand2, EvidenceRecord.Outcome.PASSED, exit_code=0)

            # Non-founder denied
            self.assertEqual(
                accept_task_delivery(
                    self.owner, self.project, self.task, cand2, 'Not founder', 4, repo_root=root
                ).status,
                'denied',
            )
            # Founder succeeds
            ok = accept_task_delivery(
                self.founder, self.project, self.task, cand2, 'All fresh and green', 4, repo_root=root
            )
            self.assertEqual(ok.status, 'ok')
            self.task.refresh_from_db()
            self.assertTrue(self.task.is_completed)
            self.assertEqual(ApprovalEvent.objects.filter(decision=ApprovalEvent.Decision.ACCEPTED).count(), 1)

    def test_gap3_founder_rework_requires_reason_and_transitions_task(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'app.py').write_text('x = 1\n', encoding='utf-8')
            cand = record_candidate_manifest(
                self.owner, self.project, 'cand-rw', ['app.py'], repo_root=root
            ).payload

            blank_reason = request_task_rework(self.founder, self.project, self.task, cand, '   ', 4)
            self.assertEqual(blank_reason.status, 'validation_error')

            ok = request_task_rework(
                self.founder, self.project, self.task, cand, 'Add edge-case test for empty input', 4
            )
            self.assertEqual(ok.status, 'ok')
            self.task.refresh_from_db()
            self.assertEqual(self.task.workflow_state, Task.WorkflowState.REWORK)
            self.assertEqual(ApprovalEvent.objects.filter(decision=ApprovalEvent.Decision.REWORK).count(), 1)

    def test_th1_manifest_rejects_traversal_denied_files_and_symlinks(self):
        with TemporaryDirectory() as tmp, TemporaryDirectory() as outside:
            root = Path(tmp)
            (root / '.env').write_text('DJANGO_SECRET_KEY=topsecret\n', encoding='utf-8')
            outside_file = Path(outside) / 'secret.txt'
            outside_file.write_text('outside-data', encoding='utf-8')

            # Traversal rejected
            r_trav = record_candidate_manifest(
                self.owner, self.project, 'cand-t1', ['../secret.txt'], repo_root=root
            )
            self.assertEqual(r_trav.status, 'validation_error')

            # Absolute path rejected
            r_abs = record_candidate_manifest(
                self.owner, self.project, 'cand-t2', [str(outside_file)], repo_root=root
            )
            self.assertEqual(r_abs.status, 'validation_error')

            # Denied sensitive filename rejected
            r_env = record_candidate_manifest(
                self.owner, self.project, 'cand-t3', ['.env'], repo_root=root
            )
            self.assertEqual(r_env.status, 'validation_error')

            # Symlink pointing outside repo rejected (skip if OS disallows creating symlinks without privilege)
            link_path = root / 'escape.py'
            try:
                os.symlink(outside_file, link_path)
            except OSError:
                pass
            else:
                r_link = record_candidate_manifest(
                    self.owner, self.project, 'cand-t4', ['escape.py'], repo_root=root
                )
                self.assertEqual(r_link.status, 'validation_error')

            self.assertEqual(CandidateManifest.objects.count(), 0)

    @override_settings(SECRET_KEY='super-secret-runtime-key-1234567890')
    def test_th4_editor_packet_redacts_secrets_and_omits_denied_paths(self):
        record_decision(
            self.owner,
            self.project,
            self.rev,
            title='Auth ADR',
            rationale=f'Never leak {settings.SECRET_KEY} or api_key=abc123456',
        )
        res = build_editor_packet(
            self.owner,
            self.project,
            self.task,
            allowed_files=['projects/models.py', '.env', 'certs/private.pem'],
        )
        self.assertEqual(res.status, 'ok')
        packet = res.payload['text']
        self.assertNotIn('super-secret-runtime-key-1234567890', packet)
        self.assertNotIn('abc123456', packet)
        self.assertIn('[REDACTED]', packet)
        self.assertIn('projects/models.py', packet)
        self.assertNotIn('certs/private.pem', res.payload['allowed_files'])
        self.assertNotIn('.env', res.payload['allowed_files'])
        self.assertIn('.env', res.payload['blocked_paths'])
