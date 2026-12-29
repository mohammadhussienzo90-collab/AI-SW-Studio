"""Red->Green Tests for G2 Audit Gap Fixes:
1. task_toggle ('Complete' button) cannot bypass founder_accept or mandatory verification cases,
   and legacy 'Complete' button is removed from project_detail.html.
2. export_project includes redacted evidence_records and project_export handles >10MB validation_error safely.
3. task_accept and task_rework return HTTP 409 Conflict (not 302) on stale expected_version,
   with accurate non-revision conflict banner copy.
4. task_packet accepts optional ?files=... query list and omits ADR-005 denied paths in UI preview.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib import admin as django_admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse

from .evidence import record_candidate_manifest, record_evidence, summarize_test_bar
from .models import (
    ActivityLog,
    ApprovalEvent,
    ArchitectureDecision,
    CandidateManifest,
    EvidenceRecord,
    Project,
    Requirement,
    RequirementRevision,
    Task,
    VerificationCase,
)
from .services import archive_project, restore_project
from .traceability import ServiceResult, accept_revision, create_revision, transition_task

User = get_user_model()


def _make_user(username, *, founder=False):
    user = User.objects.create_user(username=username, password='test-password-123!')
    if founder:
        perm = Permission.objects.get(
            content_type__app_label='projects', codename='founder_accept'
        )
        user.user_permissions.add(perm)
    return user


class G2GapFixesTests(TestCase):
    def setUp(self):
        self.owner = _make_user('gap_owner')
        self.founder = _make_user('gap_founder', founder=True)
        self.project = Project.objects.create(
            title='Gap Fix Project',
            brief='Close G2 audit findings.',
            status=Project.Status.IN_PROGRESS,
            owner=self.owner,
        )
        self.req = Requirement.objects.create(project=self.project, key='REQ-G2', version=0)
        self.rev = create_revision(
            self.owner, self.project, self.req, 'Mandatory evidence cannot be bypassed.'
        ).payload
        accept_revision(self.founder, self.project, self.rev, expected_version=0)
        self.task = Task.objects.create(
            project=self.project,
            requirement_revision=self.rev,
            title='Harden task toggle',
        )
        self.case = VerificationCase.objects.create(
            task=self.task,
            code='TC-BYPASS',
            expected_outcome='Blocks toggle shortcut',
            is_mandatory=True,
        )

    def test_detail_ui_hides_legacy_complete_toggle_button(self):
        self.client.force_login(self.owner)
        resp = self.client.get(reverse('projects:detail', args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        transition_url = reverse('projects:task_transition', args=[self.project.pk, self.task.pk])
        toggle_url = reverse('projects:task_toggle', args=[self.project.pk, self.task.pk])
        self.assertContains(resp, f'action="{transition_url}"')
        self.assertNotContains(resp, f'action="{toggle_url}"')

    def test_task_toggle_blocks_non_founder_and_blocks_mandatory_cases_even_for_founder(self):
        toggle_url = reverse('projects:task_toggle', args=[self.project.pk, self.task.pk])

        # Non-founder owner cannot accept via task_toggle
        self.client.force_login(self.owner)
        denied = self.client.post(toggle_url)
        self.assertEqual(denied.status_code, 403)
        self.task.refresh_from_db()
        self.assertEqual(self.task.workflow_state, Task.WorkflowState.DRAFT)

        # Even founder cannot bypass mandatory VerificationCase via task_toggle
        self.client.force_login(self.founder)
        blocked = self.client.post(toggle_url, follow=True)
        self.assertEqual(blocked.status_code, 200)
        self.task.refresh_from_db()
        self.assertNotEqual(self.task.workflow_state, Task.WorkflowState.ACCEPTED)
        self.assertFalse(self.task.is_completed)

    def test_export_includes_redacted_evidence_records_and_handles_export_error(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'ok.py').write_text('x = 1\n', encoding='utf-8')
            cand = record_candidate_manifest(
                self.owner, self.project, 'cand-exp-1', ['ok.py'], repo_root=root
            ).payload
            record_evidence(
                self.owner,
                self.project,
                self.case,
                cand,
                EvidenceRecord.Outcome.PASSED,
                artifact_ref='logs/run.txt',
                exit_code=0,
            )

        self.client.force_login(self.owner)
        exp_url = reverse('projects:export', args=[self.project.pk])
        resp = self.client.get(exp_url)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn('evidence_records', data)
        self.assertEqual(len(data['evidence_records']), 1)
        ev = data['evidence_records'][0]
        self.assertEqual(ev['case_code'], 'TC-BYPASS')
        self.assertEqual(ev['candidate_id'], 'cand-exp-1')
        self.assertEqual(ev['outcome'], 'passed')
        self.assertEqual(ev['exit_code'], 0)
        self.assertEqual(ev['artifact_ref'], 'logs/run.txt')

        # Oversized / validation_error export returns 400 JSON instead of crashing JsonResponse(None)
        with patch(
            'projects.views.export_project',
            return_value=ServiceResult('validation_error', message='Export exceeds 10 MB limit.'),
        ):
            bad = self.client.get(exp_url)
            self.assertEqual(bad.status_code, 400)
            self.assertIn('10 MB', bad.json()['error'])

    def test_task_accept_and_rework_return_409_on_stale_expected_version(self):
        transition_task(self.owner, self.project, self.task, 'draft', 'ready', 1)
        transition_task(self.owner, self.project, self.task, 'ready', 'in_progress', 2)
        transition_task(self.owner, self.project, self.task, 'in_progress', 'in_review', 3)
        self.task.refresh_from_db()

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'ok.py').write_text('x = 1\n', encoding='utf-8')
            with patch('projects.evidence._default_repo_root', return_value=root):
                cand = record_candidate_manifest(
                    self.owner, self.project, 'cand-409', ['ok.py'], repo_root=root
                ).payload
                record_evidence(
                    self.owner,
                    self.project,
                    self.case,
                    cand,
                    EvidenceRecord.Outcome.PASSED,
                    exit_code=0,
                )

                self.client.force_login(self.founder)
                stale_accept = self.client.post(
                    reverse('projects:task_accept', args=[self.project.pk, self.task.pk]),
                    {'candidate_id': cand.pk, 'expected_version': 99, 'reason': 'Stale tab'},
                )
                self.assertEqual(stale_accept.status_code, 409)
                self.assertContains(stale_accept, 'CONFLICT', status_code=409)
                self.assertNotContains(stale_accept, 'kept below as Draft', status_code=409)

                stale_rework = self.client.post(
                    reverse('projects:task_rework', args=[self.project.pk, self.task.pk]),
                    {'candidate_id': cand.pk, 'expected_version': 99, 'reason': 'Stale rework'},
                )
                self.assertEqual(stale_rework.status_code, 409)
                self.assertContains(stale_rework, 'CONFLICT', status_code=409)

    def test_task_packet_accepts_allowed_files_query_and_omits_sensitive_paths(self):
        self.client.force_login(self.owner)
        pkt_url = reverse('projects:task_packet', args=[self.project.pk, self.task.pk])
        resp = self.client.get(pkt_url, {'files': 'projects/views.py, .env'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '- projects/views.py')
        self.assertContains(resp, 'Omitted Sensitive Paths (1)')
        self.assertNotContains(resp, '- .env')

    def test_crack1_transition_and_toggle_cannot_bypass_acceptance_gate(self):
        # Task with ZERO verification cases still cannot be accepted via /toggle/ or /transition/
        bare_task = Task.objects.create(project=self.project, title='Zero-case task')
        transition_task(self.owner, self.project, bare_task, 'draft', 'ready', 1)
        transition_task(self.owner, self.project, bare_task, 'ready', 'in_progress', 2)
        transition_task(self.owner, self.project, bare_task, 'in_progress', 'in_review', 3)
        bare_task.refresh_from_db()

        self.client.force_login(self.founder)

        # Crack 1a: POST /transition/ with target_state=accepted must NOT accept task
        r_trans = self.client.post(
            reverse('projects:task_transition', args=[self.project.pk, bare_task.pk]),
            {
                'expected_state': 'in_review',
                'target_state': 'accepted',
                'expected_version': bare_task.version,
            },
            follow=True,
        )
        self.assertEqual(r_trans.status_code, 200)
        bare_task.refresh_from_db()
        self.assertEqual(bare_task.workflow_state, Task.WorkflowState.IN_REVIEW)
        self.assertEqual(ApprovalEvent.objects.count(), 0)

        # Crack 1b: POST /toggle/ even on a zero-case task must NOT accept task
        r_tog = self.client.post(
            reverse('projects:task_toggle', args=[self.project.pk, bare_task.pk]),
            follow=True,
        )
        self.assertEqual(r_tog.status_code, 200)
        bare_task.refresh_from_db()
        self.assertNotEqual(bare_task.workflow_state, Task.WorkflowState.ACCEPTED)

    def test_crack2_admin_and_queryset_protect_immutable_history_and_audit(self):
        # QuerySet bulk delete on RequirementRevision must be blocked
        with self.assertRaises(ValidationError):
            RequirementRevision.objects.filter(pk=self.rev.pk).delete()
        self.assertTrue(RequirementRevision.objects.filter(pk=self.rev.pk).exists())

        # Admin permissions block add/change/delete on immutable/append-only audit models
        staff_super = User.objects.create_superuser(
            username='admin_checker', email='a@example.com', password='test-password-123!'
        )
        req = RequestFactory().get('/admin/')
        req.user = staff_super
        for model in (RequirementRevision, ActivityLog, ApprovalEvent, EvidenceRecord):
            model_admin = django_admin.site._registry[model]
            self.assertFalse(model_admin.has_add_permission(req), f'{model.__name__} add')
            self.assertFalse(model_admin.has_change_permission(req), f'{model.__name__} change')
            self.assertFalse(model_admin.has_delete_permission(req), f'{model.__name__} delete')
            self.assertIsNone(model_admin.actions, f'{model.__name__} bulk actions')

        cand_admin = django_admin.site._registry[CandidateManifest]
        self.assertFalse(cand_admin.has_change_permission(req))
        self.assertFalse(cand_admin.has_delete_permission(req))

        proj_admin = django_admin.site._registry[Project]
        task_inline = proj_admin.inlines[0]
        self.assertIn('workflow_state', getattr(task_inline, 'readonly_fields', ()))

    def test_b1_requirement_and_adr_admins_block_bypass_and_delete(self):
        staff_super = User.objects.create_superuser(
            username='b1_checker', email='b1@example.com', password='test-password-123!'
        )
        req = RequestFactory().get('/admin/')
        req.user = staff_super

        # RequirementAdmin must lock current_revision & version and block delete / bulk actions
        req_admin = django_admin.site._registry[Requirement]
        self.assertIn('current_revision', req_admin.readonly_fields)
        self.assertIn('version', req_admin.readonly_fields)
        self.assertFalse(req_admin.has_delete_permission(req))
        self.assertIsNone(req_admin.actions)

        # ArchitectureDecisionAdmin must be immutable read-only like other audit models
        adr_admin = django_admin.site._registry[ArchitectureDecision]
        for field in (
            'project',
            'requirement_revision',
            'title',
            'rationale',
            'version',
            'status',
            'superseded_by',
            'created_by',
        ):
            self.assertIn(field, adr_admin.readonly_fields)
        self.assertFalse(adr_admin.has_add_permission(req))
        self.assertFalse(adr_admin.has_change_permission(req))
        self.assertFalse(adr_admin.has_delete_permission(req))
        self.assertIsNone(adr_admin.actions)

        # HTTP check: staff user with change_requirement (NO founder_accept) cannot accept via admin POST
        staff_editor = User.objects.create_user(
            username='b1_staff_editor',
            password='test-password-123!',
            is_staff=True,
        )
        change_req_perm = Permission.objects.get(
            content_type__app_label='projects', codename='change_requirement'
        )
        staff_editor.user_permissions.add(change_req_perm)
        draft_rev = create_revision(
            self.owner, self.project, self.req, 'Unaccepted draft via admin test'
        ).payload
        self.client.force_login(staff_editor)
        self.client.post(
            f'/admin/projects/requirement/{self.req.pk}/change/',
            {
                'project': self.project.pk,
                'key': self.req.key,
                'current_revision': draft_rev.pk,
                '_save': 'Save',
            },
        )
        self.req.refresh_from_db()
        self.assertNotEqual(self.req.current_revision_id, draft_rev.pk)

    def test_b2_project_and_requirement_admins_block_cascade_delete(self):
        staff_super = User.objects.create_superuser(
            username='b2_checker', email='b2@example.com', password='test-password-123!'
        )
        req = RequestFactory().get('/admin/')
        req.user = staff_super

        proj_admin = django_admin.site._registry[Project]
        self.assertFalse(proj_admin.has_delete_permission(req))
        self.assertIsNone(proj_admin.actions)

        req_admin = django_admin.site._registry[Requirement]
        self.assertFalse(req_admin.has_delete_permission(req))
        self.assertIsNone(req_admin.actions)

        # HTTP check: even superuser cannot cascade-delete a Requirement with revisions via admin
        isolated_req = Requirement.objects.create(project=self.project, key='REQ-B2', version=0)
        isolated_rev = create_revision(self.owner, self.project, isolated_req, 'Keep me').payload
        self.client.force_login(staff_super)
        resp = self.client.post(
            f'/admin/projects/requirement/{isolated_req.pk}/delete/',
            {'post': 'yes'},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(RequirementRevision.objects.filter(pk=isolated_rev.pk).exists())

    def test_crack3_test_bar_matches_acceptance_on_requirement_revision_change(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'ok.py').write_text('x = 1\n', encoding='utf-8')
            cand = record_candidate_manifest(
                self.owner, self.project, 'cand-rev-sync', ['ok.py'], repo_root=root
            ).payload
            # Evidence recorded while task points to rev 1
            record_evidence(
                self.owner, self.project, self.case, cand, EvidenceRecord.Outcome.SKIPPED
            )
            self.client.force_login(self.owner)
            skipped_page = self.client.get(reverse('projects:detail', args=[self.project.pk]))
            self.assertContains(skipped_page, 'SKIPPED: 1')

            record_evidence(
                self.owner, self.project, self.case, cand, EvidenceRecord.Outcome.PASSED, exit_code=0
            )
            bar_v1 = summarize_test_bar(self.project, repo_root=root)
            self.assertEqual(bar_v1['counts']['PASSED'], 1)

            # Task switches to rev 2 -> Test Bar must NOT report rev 1 PASSED as valid for rev 2
            rev2 = create_revision(self.owner, self.project, self.req, 'Updated scope v2').payload
            Task.objects.filter(pk=self.task.pk).update(requirement_revision=rev2)
            bar_v2 = summarize_test_bar(self.project, repo_root=root)
            self.assertEqual(bar_v2['counts']['PASSED'], 0)
            self.assertEqual(bar_v2['counts']['NEVER RUN'], 1)

    def test_crack4_invalid_or_missing_candidate_id_returns_clean_redirect_not_500(self):
        self.client.force_login(self.founder)
        for url_name in ('projects:task_accept', 'projects:task_rework'):
            url = reverse(url_name, args=[self.project.pk, self.task.pk])
            for bad_val in ('', 'not-an-int'):
                resp = self.client.post(
                    url,
                    {'candidate_id': bad_val, 'expected_version': 1, 'reason': 'Test'},
                )
                self.assertEqual(resp.status_code, 302)


class G2AtomicAuditTests(TransactionTestCase):
    def test_crack5_archive_and_restore_roll_back_if_audit_fails(self):
        owner = _make_user('atomic_owner')
        project = Project.objects.create(
            title='Atomic Archive Project',
            status=Project.Status.IN_PROGRESS,
            owner=owner,
        )
        with patch('projects.services.log_activity', side_effect=RuntimeError('audit db error')):
            with self.assertRaises(RuntimeError):
                archive_project(project, actor=owner)
        project.refresh_from_db()
        self.assertEqual(project.status, Project.Status.IN_PROGRESS)

        # Archive cleanly, then verify restore also rolls back on audit failure
        self.assertTrue(archive_project(project, actor=owner))
        project.refresh_from_db()
        self.assertEqual(project.status, Project.Status.ARCHIVED)

        with patch('projects.services.log_activity', side_effect=RuntimeError('audit db error')):
            with self.assertRaises(RuntimeError):
                restore_project(project, actor=owner)
        project.refresh_from_db()
        self.assertEqual(project.status, Project.Status.ARCHIVED)

