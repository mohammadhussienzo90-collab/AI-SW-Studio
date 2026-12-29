"""I1-05: Dashboard shows per-project requirement/ADR summary without N+1 queries."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .evidence import record_candidate_manifest
from .models import (
    ArchitectureDecision,
    EvidenceRecord,
    Project,
    Requirement,
    RequirementRevision,
    Task,
    VerificationCase,
)

User = get_user_model()


def _seed_project(title, accepted=True, extra_req=True, adr=True):
    project = Project.objects.create(title=title, status=Project.Status.IN_PROGRESS)
    req = Requirement.objects.create(project=project, key='REQ-01', version=0)
    rev = RequirementRevision.objects.create(requirement=req, revision_number=1, content='Scope')
    if accepted:
        Requirement.objects.filter(pk=req.pk).update(current_revision=rev, version=1)
    if extra_req:
        Requirement.objects.create(project=project, key='REQ-02', version=0)
    if adr:
        ArchitectureDecision.objects.create(
            project=project,
            requirement_revision=rev,
            title='Use SQLite',
            rationale='Local first.',
        )
    return project


class DashboardTraceabilitySummaryTests(TestCase):
    def setUp(self):
        self.viewer = User.objects.create_user(username='dash_viewer', password='test-password-123!')
        self.client.force_login(self.viewer)

    def test_dashboard_shows_accepted_requirements_and_active_adrs_per_project(self):
        _seed_project('Traceable App')
        response = self.client.get(reverse('projects:home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Requirements 1/2 accepted')
        self.assertContains(response, 'ADRs 1 active')

    def test_dashboard_query_count_constant_for_1_vs_10_projects(self):
        _seed_project('Only One')
        with CaptureQueriesContext(connection) as one:
            self.client.get(reverse('projects:home'))

        for i in range(9):
            _seed_project(f'Project {i}')
        with CaptureQueriesContext(connection) as ten:
            self.client.get(reverse('projects:home'))

        self.assertEqual(
            len(one.captured_queries),
            len(ten.captured_queries),
            msg='Dashboard query count must not grow with the number of projects (N+1).',
        )

    def test_project_detail_query_count_constant_for_1_vs_30_revisions_and_cases(self):
        def build_populated_project(title, *, num_reqs, revs_per_req, num_tasks):
            proj = Project.objects.create(
                title=title, status=Project.Status.IN_PROGRESS, owner=self.viewer
            )
            cand = record_candidate_manifest(
                self.viewer, proj, 'cand-q', ['README.md']
            ).payload
            latest_rev = None
            for r_idx in range(1, num_reqs + 1):
                req = Requirement.objects.create(project=proj, key=f'REQ-{r_idx:02d}', version=0)
                for rev_n in range(1, revs_per_req + 1):
                    latest_rev = RequirementRevision.objects.create(
                        requirement=req,
                        revision_number=rev_n,
                        content=f'Revision {rev_n} for {req.key}',
                        created_by=self.viewer,
                    )
                Requirement.objects.filter(pk=req.pk).update(current_revision=latest_rev, version=1)
                ArchitectureDecision.objects.create(
                    project=proj,
                    requirement_revision=latest_rev,
                    title=f'ADR for {req.key}',
                    rationale='Constant query budget.',
                    created_by=self.viewer,
                )

            for t_idx in range(1, num_tasks + 1):
                task = Task.objects.create(
                    project=proj,
                    requirement_revision=latest_rev,
                    title=f'Task {t_idx}',
                    workflow_state=Task.WorkflowState.IN_PROGRESS,
                )
                case = VerificationCase.objects.create(
                    task=task,
                    code=f'TC-{t_idx}',
                    expected_outcome='No N+1 queries',
                    is_mandatory=True,
                )
                EvidenceRecord.objects.create(
                    verification_case=case,
                    case_version=case.frozen_version,
                    requirement_revision=latest_rev,
                    candidate=cand,
                    outcome=EvidenceRecord.Outcome.PASSED,
                    exit_code=0,
                    recorded_by=self.viewer,
                )
            return proj

        small = build_populated_project('Small Detail', num_reqs=1, revs_per_req=1, num_tasks=1)
        large = build_populated_project('Large Detail', num_reqs=5, revs_per_req=6, num_tasks=10)

        with CaptureQueriesContext(connection) as q_small:
            r1 = self.client.get(reverse('projects:detail', args=[small.pk]))
        self.assertEqual(r1.status_code, 200)

        with self.assertNumQueries(len(q_small.captured_queries)):
            r2 = self.client.get(reverse('projects:detail', args=[large.pk]))
        self.assertEqual(r2.status_code, 200)
        self.assertContains(r2, 'Revision 6 for REQ-05')
        self.assertContains(r2, 'PASSED: 10')
