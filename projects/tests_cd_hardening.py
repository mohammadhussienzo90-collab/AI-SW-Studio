"""Red->Green tests for CD-02 (CE-1, CE-3) and CD-05 (studio_bundle v1.0 additive fields)."""

from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from .evidence import (
    _compute_bundle_sha256,
    accept_task_delivery,
    check_manifest_freshness,
    evaluate_acceptance,
    export_project,
    import_project_bundle,
    record_candidate_manifest,
    record_evidence,
)
from .models import (
    ActivityLog,
    ApprovalEvent,
    ArchitectureDecision,
    EvidenceRecord,
    Project,
    Requirement,
    Task,
    VerificationCase,
)
from .traceability import (
    accept_revision,
    add_task_dependency,
    create_revision,
    record_decision,
    supersede_decision,
    transition_task,
)

User = get_user_model()


def _make_user(username, *, founder=False):
    user = User.objects.create_user(username=username, password='test-password-123!')
    if founder:
        perm = Permission.objects.get(
            content_type__app_label='projects', codename='founder_accept'
        )
        user.user_permissions.add(perm)
    return user


class CD02AndCD05HardeningTests(TestCase):
    def setUp(self):
        self.owner = _make_user('cd_owner')
        self.founder = _make_user('cd_founder', founder=True)
        self.project = Project.objects.create(
            title='CD Hardening', status=Project.Status.IN_PROGRESS, owner=self.owner
        )
        self.req = Requirement.objects.create(project=self.project, key='REQ-CD', version=0)
        self.rev1 = create_revision(self.owner, self.project, self.req, 'Rev 1').payload
        accept_revision(self.founder, self.project, self.rev1, expected_version=0)
        self.task = Task.objects.create(
            project=self.project, requirement_revision=self.rev1, title='CD Task'
        )
        transition_task(self.owner, self.project, self.task, 'draft', 'ready', 1)
        transition_task(self.owner, self.project, self.task, 'ready', 'in_progress', 2)
        transition_task(self.owner, self.project, self.task, 'in_progress', 'in_review', 3)
        self.task.refresh_from_db()
        self.case = VerificationCase.objects.create(
            task=self.task, code='TC-CD1', expected_outcome='Passes', is_mandatory=True
        )

    def test_ce1_superseded_or_null_requirement_blocks_acceptance(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'a.py').write_text('x = 1\n', encoding='utf-8')
            cand = record_candidate_manifest(
                self.owner, self.project, 'cand-ce1', ['a.py'], repo_root=root
            ).payload
            record_evidence(
                self.owner, self.project, self.case, cand, EvidenceRecord.Outcome.PASSED, exit_code=0
            )
            self.assertEqual(
                evaluate_acceptance(self.project, self.task, cand, repo_root=root).status, 'ok'
            )

            # Accepting rev2 supersedes rev1 -> task bound to rev1 must be blocked as UNVERIFIED
            rev2 = create_revision(self.owner, self.project, self.req, 'Rev 2').payload
            accept_revision(self.founder, self.project, rev2, expected_version=1)
            blocked = evaluate_acceptance(self.project, self.task, cand, repo_root=root)
            self.assertEqual(blocked.status, 'blocked')
            self.assertIn('UNVERIFIED', blocked.message.upper())

            # Unlinked task (requirement_revision=None) must also be blocked
            Task.objects.filter(pk=self.task.pk).update(requirement_revision=None)
            self.task.refresh_from_db()
            blocked_null = evaluate_acceptance(self.project, self.task, cand, repo_root=root)
            self.assertEqual(blocked_null.status, 'blocked')

    def test_ce3_passed_with_nonzero_exit_code_is_blocked(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'a.py').write_text('x = 1\n', encoding='utf-8')
            cand = record_candidate_manifest(
                self.owner, self.project, 'cand-ce3', ['a.py'], repo_root=root
            ).payload
            res = record_evidence(
                self.owner, self.project, self.case, cand, EvidenceRecord.Outcome.PASSED, exit_code=1
            )
            if res.status == 'ok':
                gate = evaluate_acceptance(self.project, self.task, cand, repo_root=root)
                self.assertEqual(gate.status, 'blocked')
            else:
                self.assertEqual(res.status, 'validation_error')

    def test_cd05_export_bundle_v1_additive_integrity_fields(self):
        dep_task = Task.objects.create(
            project=self.project, requirement_revision=self.rev1, title='Dep Task'
        )
        add_task_dependency(self.owner, self.project, self.task, dep_task)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'a.py').write_text('x = 1\n', encoding='utf-8')
            record_candidate_manifest(
                self.owner, self.project, 'cand-exp', ['a.py'], repo_root=root
            )
        ActivityLog.objects.bulk_create([
            ActivityLog(
                project=self.project,
                actor=self.owner,
                action=ActivityLog.Action.UPDATED,
                summary=f'ev {i}',
            )
            for i in range(205)
        ])
        data = export_project(self.owner, self.project).payload
        self.assertEqual(data.get('schema_id'), 'ai-sw-studio.bundle')
        self.assertEqual(data.get('schema_version'), '1.0')
        self.assertIn('exported_at_utc', data)
        self.assertEqual(len(data.get('payload_sha256', '')), 64)
        self.assertIn('a.py', data['candidates'][0].get('file_hashes', {}))
        self.assertTrue(data.get('activities_truncated'))
        self.assertGreaterEqual(data.get('activity_total_count', 0), 205)
        task_row = next(t for t in data['tasks'] if t['id'] == self.task.pk)
        self.assertIn(dep_task.pk, task_row.get('depends_on_ids', []))
        self.assertEqual(task_row.get('requirement_revision_number'), 1)

    def test_rt5_import_project_bundle_round_trip_and_tamper_rejection(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'a.py').write_text('x = 1\n', encoding='utf-8')
            adr1 = record_decision(
                self.owner, self.project, self.rev1, title='ADR v1', rationale='Initial design'
            ).payload
            supersede_decision(
                self.owner,
                self.project,
                adr1,
                self.rev1,
                title='ADR v2',
                rationale='Refined design',
                expected_version=1,
            )
            cand = record_candidate_manifest(
                self.owner, self.project, 'cand-rt5', ['a.py'], repo_root=root
            ).payload
            record_evidence(
                self.owner, self.project, self.case, cand, EvidenceRecord.Outcome.PASSED, exit_code=0
            )
            acc_res = accept_task_delivery(
                self.founder,
                self.project,
                self.task,
                cand,
                reason='Verified before export',
                expected_version=self.task.version,
                repo_root=root,
            )
            self.assertEqual(acc_res.status, 'ok', acc_res.message)
            exported = export_project(self.owner, self.project).payload

            # Tampered bundle must fail digest check with zero new projects created
            import copy

            tampered = copy.deepcopy(exported)
            tampered['project']['title'] = 'Tampered Title'
            projects_before = Project.objects.count()
            self.assertEqual(import_project_bundle(self.owner, tampered).status, 'validation_error')
            self.assertEqual(Project.objects.count(), projects_before)

            # Unsupported schema version must fail cleanly
            bad_ver = copy.deepcopy(exported)
            bad_ver['schema_version'] = '9.9'
            self.assertEqual(import_project_bundle(self.owner, bad_ver).status, 'validation_error')
            self.assertEqual(Project.objects.count(), projects_before)

            # Signed bundle injecting a denied artifact_ref (e.g. ../.env) must be rejected atomically
            poisoned = copy.deepcopy(exported)
            poisoned['evidence_records'][0]['artifact_ref'] = '../.env'
            poisoned['payload_sha256'] = _compute_bundle_sha256(poisoned)
            self.assertEqual(import_project_bundle(self.owner, poisoned).status, 'validation_error')
            self.assertEqual(Project.objects.count(), projects_before)

            # Valid bundle imports atomically into a new project preserving graph, ADRs, approvals, hashes & verdict
            res = import_project_bundle(self.owner, exported)
            self.assertEqual(res.status, 'ok', res.message)
            imported = res.payload
            self.assertNotEqual(imported.pk, self.project.pk)
            self.assertEqual(imported.title, self.project.title)
            self.assertEqual(imported.requirements.count(), 1)
            self.assertEqual(imported.decisions.count(), 2)
            sup_adr = imported.decisions.get(status=ArchitectureDecision.Status.SUPERSEDED)
            act_adr = imported.decisions.get(status=ArchitectureDecision.Status.ACTIVE)
            self.assertEqual(sup_adr.superseded_by_id, act_adr.pk)
            self.assertEqual(imported.approvals.count(), 1)
            self.assertEqual(imported.approvals.first().decision, ApprovalEvent.Decision.ACCEPTED)
            imp_req = imported.requirements.first()
            self.assertIsNotNone(imp_req.current_revision_id)
            imp_task = imported.tasks.first()
            self.assertEqual(imp_task.requirement_revision_id, imp_req.current_revision_id)
            imp_cand = imported.candidates.first()
            self.assertEqual(imp_cand.file_hashes, cand.file_hashes)
            is_fresh, changed = check_manifest_freshness(imp_cand, repo_root=root)
            self.assertTrue(is_fresh, changed)
            self.assertEqual(
                evaluate_acceptance(imported, imp_task, imp_cand, repo_root=root).status,
                'ok',
            )
