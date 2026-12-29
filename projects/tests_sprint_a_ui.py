"""Sprint Option A V-Model Red->Green Tests: Full Browser-Only G2 Workflow UI.

Covers bottom-up:
1. Unit/Form validation for new forms (Requirement, ADR supersede, Case, Candidate, Evidence)
2. Integration HTTP + Auth (302/403) + CSRF (enforce_csrf_checks=True) + 409 Conflict
3. System/E2E: Complete D3-02 first workflow purely via HTTP requests (zero ORM shortcuts)
"""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase
from django.urls import reverse

from .forms import (
    CandidateManifestForm,
    DecisionSupersedeForm,
    EvidenceRecordForm,
    RequirementCreateForm,
    VerificationCaseForm,
)
from .models import (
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

User = get_user_model()


def _make_user(username, *, founder=False, add_project=False):
    user = User.objects.create_user(username=username, password='test-password-123!')
    codenames = []
    if founder:
        codenames.append('founder_accept')
    if add_project:
        codenames.append('add_project')
    if codenames:
        perms = Permission.objects.filter(
            content_type__app_label='projects', codename__in=codenames
        )
        user.user_permissions.add(*perms)
    return user


class SprintAFormUnitTests(TestCase):
    def test_new_forms_reject_blank_required_inputs(self):
        self.assertFalse(RequirementCreateForm({'key': '   ', 'content': ''}).is_valid())
        self.assertFalse(
            DecisionSupersedeForm(
                {'requirement_revision': '', 'title': ' ', 'rationale': ' ', 'expected_version': ''}
            ).is_valid()
        )
        self.assertFalse(
            VerificationCaseForm({'code': '  ', 'expected_outcome': ' '}).is_valid()
        )
        self.assertFalse(
            CandidateManifestForm({'candidate_id': ' ', 'declared_files': ' '}).is_valid()
        )
        self.assertFalse(
            EvidenceRecordForm({'candidate_id': '', 'outcome': 'bogus'}).is_valid()
        )


class SprintAHttpAndEndToEndTests(TestCase):
    def setUp(self):
        self.founder = _make_user('sprint_founder', founder=True, add_project=True)
        self.outsider = _make_user('sprint_outsider')

    def test_new_endpoints_enforce_csrf_and_permissions(self):
        project = Project.objects.create(
            title='Auth Guard Project', status=Project.Status.IN_PROGRESS, owner=self.founder
        )
        req_url = reverse('projects:requirement_create', args=[project.pk])

        # Anonymous redirected to login
        anon = self.client.post(req_url, {'key': 'REQ-01', 'content': 'Draft'})
        self.assertEqual(anon.status_code, 302)
        self.assertIn(reverse('login'), anon['Location'])

        # Outsider gets 403
        self.client.force_login(self.outsider)
        self.assertEqual(
            self.client.post(req_url, {'key': 'REQ-01', 'content': 'Draft'}).status_code, 403
        )

        # Missing CSRF rejected with 403
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.founder)
        self.assertEqual(
            csrf_client.post(req_url, {'key': 'REQ-01', 'content': 'Draft'}).status_code, 403
        )

    def test_decision_supersede_stale_version_returns_409_conflict(self):
        project = Project.objects.create(
            title='ADR Conflict Project', status=Project.Status.IN_PROGRESS, owner=self.founder
        )
        req = Requirement.objects.create(project=project, key='REQ-01', version=0)
        rev = RequirementRevision.objects.create(requirement=req, revision_number=1, content='Scope')
        adr = ArchitectureDecision.objects.create(
            project=project, requirement_revision=rev, title='ADR v1', rationale='Initial', version=1
        )
        self.client.force_login(self.founder)
        url = reverse('projects:decision_supersede', args=[project.pk, adr.pk])

        stale = self.client.post(
            url,
            {
                'requirement_revision': rev.pk,
                'title': 'ADR v2',
                'rationale': 'Stale attempt',
                'expected_version': 99,
            },
        )
        self.assertEqual(stale.status_code, 409)
        self.assertContains(stale, 'CONFLICT', status_code=409)
        adr.refresh_from_db()
        self.assertEqual(adr.status, ArchitectureDecision.Status.ACTIVE)

    def test_full_end_to_end_d3_02_workflow_via_http_only(self):
        self.client.force_login(self.founder)

        # 1. Create Project via UI form
        r_proj = self.client.post(
            reverse('projects:create'),
            {'title': 'E2E Studio Pilot', 'brief': 'Full loop via browser', 'status': 'in_progress'},
        )
        self.assertEqual(r_proj.status_code, 302)
        project = Project.objects.get(title='E2E Studio Pilot')
        detail_url = reverse('projects:detail', args=[project.pk])

        # 2. Create Requirement + initial draft Rev 1 via HTTP
        r_req = self.client.post(
            reverse('projects:requirement_create', args=[project.pk]),
            {'key': 'REQ-100', 'content': 'End-to-end traceability must work in browser.'},
        )
        self.assertEqual(r_req.status_code, 302)
        req = Requirement.objects.get(project=project, key='REQ-100')
        rev1 = RequirementRevision.objects.get(requirement=req, revision_number=1)

        # 3. Founder accepts Rev 1 via HTTP
        r_acc = self.client.post(
            reverse('projects:revision_accept', args=[project.pk, req.pk, rev1.pk]),
            {'expected_version': 0},
        )
        self.assertEqual(r_acc.status_code, 302)
        req.refresh_from_db()
        self.assertEqual(req.current_revision_id, rev1.pk)

        # 4. Record ADR & Supersede it via HTTP
        r_adr = self.client.post(
            reverse('projects:decision_create', args=[project.pk]),
            {'requirement_revision': rev1.pk, 'title': 'SQLite First', 'rationale': 'Local offline'},
        )
        self.assertEqual(r_adr.status_code, 302)
        adr1 = ArchitectureDecision.objects.get(project=project, title='SQLite First')

        r_sup = self.client.post(
            reverse('projects:decision_supersede', args=[project.pk, adr1.pk]),
            {
                'requirement_revision': rev1.pk,
                'title': 'SQLite + Atomic Conditional Updates',
                'rationale': 'Handles concurrent tabs cleanly.',
                'expected_version': 1,
            },
        )
        self.assertEqual(r_sup.status_code, 302)
        adr1.refresh_from_db()
        self.assertEqual(adr1.status, ArchitectureDecision.Status.SUPERSEDED)

        # 5. Add Task linked to accepted rev & transition draft -> ready -> in_progress -> in_review
        r_task = self.client.post(
            reverse('projects:task_add', args=[project.pk]),
            {'title': 'Ship disposable feature', 'requirement_revision': rev1.pk},
        )
        self.assertEqual(r_task.status_code, 302)
        task = Task.objects.get(project=project, title='Ship disposable feature')
        self.assertEqual(task.requirement_revision_id, rev1.pk)

        trans_url = reverse('projects:task_transition', args=[project.pk, task.pk])
        for exp_state, tgt_state, exp_ver in [
            ('draft', 'ready', 1),
            ('ready', 'in_progress', 2),
            ('in_progress', 'in_review', 3),
        ]:
            rt = self.client.post(
                trans_url,
                {
                    'expected_state': exp_state,
                    'target_state': tgt_state,
                    'expected_version': exp_ver,
                },
            )
            self.assertEqual(rt.status_code, 302)
        task.refresh_from_db()
        self.assertEqual(task.workflow_state, Task.WorkflowState.IN_REVIEW)

        # 6. Add mandatory Verification Case via HTTP
        r_case = self.client.post(
            reverse('projects:case_create', args=[project.pk, task.pk]),
            {'code': 'E2E-1', 'expected_outcome': 'Feature returns 200 OK', 'is_mandatory': 'on'},
        )
        self.assertEqual(r_case.status_code, 302)
        case = VerificationCase.objects.get(task=task, code='E2E-1')

        # 7. Preview Manual Editor Packet via HTTP
        pkt = self.client.get(reverse('projects:task_packet', args=[project.pk, task.pk]))
        self.assertEqual(pkt.status_code, 200)
        self.assertContains(pkt, 'End-to-end traceability must work in browser.')
        self.assertContains(pkt, 'SQLite + Atomic Conditional Updates')
        self.assertContains(pkt, 'E2E-1')

        # 8. Record Candidate Manifest & Passing Evidence via HTTP (against disposable temp dir)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'feature.py').write_text('def ok(): return True\n', encoding='utf-8')
            with patch('projects.evidence._default_repo_root', return_value=root):
                r_cand = self.client.post(
                    reverse('projects:candidate_create', args=[project.pk]),
                    {'candidate_id': 'cand-e2e-1', 'declared_files': 'feature.py'},
                )
                self.assertEqual(r_cand.status_code, 302)
                cand = CandidateManifest.objects.get(project=project, candidate_id='cand-e2e-1')

                r_ev = self.client.post(
                    reverse('projects:evidence_create', args=[project.pk, case.pk]),
                    {
                        'candidate_id': cand.pk,
                        'outcome': EvidenceRecord.Outcome.PASSED,
                        'artifact_ref': 'logs/e2e.txt',
                        'exit_code': '0',
                    },
                )
                self.assertEqual(r_ev.status_code, 302)

                # 9. Verify Test Bar shows PASSED: 1 on Project Detail
                det = self.client.get(detail_url)
                self.assertEqual(det.status_code, 200)
                self.assertContains(det, 'PASSED: 1')
                self.assertContains(det, 'cand-e2e-1')

                # 10. Founder Accepts Task via HTTP -> accepted + ApprovalEvent
                r_fin = self.client.post(
                    reverse('projects:task_accept', args=[project.pk, task.pk]),
                    {
                        'candidate_id': cand.pk,
                        'expected_version': 4,
                        'reason': 'All mandatory checks fresh and passing.',
                    },
                )
                self.assertEqual(r_fin.status_code, 302)

        task.refresh_from_db()
        self.assertEqual(task.workflow_state, Task.WorkflowState.ACCEPTED)
        self.assertTrue(task.is_completed)
        self.assertEqual(ApprovalEvent.objects.filter(task=task, decision='accepted').count(), 1)

        # 11. Export offline JSON and verify full traceability chain
        exp = self.client.get(reverse('projects:export', args=[project.pk]))
        self.assertEqual(exp.status_code, 200)
        data = exp.json()
        self.assertEqual(data['project']['title'], 'E2E Studio Pilot')
        self.assertEqual(data['requirements'][0]['key'], 'REQ-100')
        self.assertEqual(len(data['decisions']), 2)
        self.assertEqual(data['tasks'][0]['workflow_state'], 'accepted')
        self.assertEqual(data['approvals'][0]['decision'], 'accepted')
