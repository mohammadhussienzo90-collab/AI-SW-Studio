"""V-Model Test-First Suite for Gate G1 (Requirements, Revisions & ADRs).

Covers the bottom-up verification layers from approved D4-02 (ADR-003) and D5-01 (ADR-004):
- T1: Stale expected_version conflict handling (accept_revision & supersede_decision)
- T2: ORM uniqueness, check constraints, and revision immutability
- T5: Same-transaction audit rollback & no post-commit hook on failure
- T6: Concurrent independent-connection submission safety
- TH-3: Founder-only acceptance permission enforcement (non-founder denied)
"""

import threading
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, close_old_connections, transaction
from django.test import TestCase, TransactionTestCase

from .models import ActivityLog, ArchitectureDecision, Project, Requirement, RequirementRevision
from .traceability import (
    accept_revision,
    create_revision,
    record_decision,
    supersede_decision,
)

User = get_user_model()


def _make_user(username, *, founder=False, can_edit=False, superuser=False):
    user = User.objects.create_user(
        username=username,
        password='test-password-123!',
        is_superuser=superuser,
    )
    codenames = []
    if founder:
        codenames.append('founder_accept')
    if can_edit:
        codenames.append('change_project')
    if codenames:
        perms = Permission.objects.filter(
            content_type__app_label='projects',
            codename__in=codenames,
        )
        user.user_permissions.add(*perms)
    return user


class RequirementRevisionContractTests(TestCase):
    def setUp(self):
        self.owner = _make_user('owner', can_edit=True)
        self.founder = _make_user('founder', founder=True, can_edit=True)
        self.outsider = _make_user('outsider')
        self.project = Project.objects.create(
            title='Studio Core',
            brief='Traceability pilot.',
            status=Project.Status.IN_PROGRESS,
            owner=self.owner,
        )
        self.other_project = Project.objects.create(
            title='Other Project',
            status=Project.Status.IDEA,
            owner=self.outsider,
        )
        self.req = Requirement.objects.create(
            project=self.project,
            key='REQ-01',
            version=0,
        )

    def test_create_revision_allocates_sequential_drafts_and_audits(self):
        r1 = create_revision(self.owner, self.project, self.req, 'Initial brief v1')
        self.assertEqual(r1.status, 'ok')
        self.assertEqual(r1.payload.revision_number, 1)
        self.assertEqual(r1.payload.status, RequirementRevision.Status.DRAFT)

        r2 = create_revision(self.owner, self.project, self.req, 'Refined brief v2')
        self.assertEqual(r2.status, 'ok')
        self.assertEqual(r2.payload.revision_number, 2)
        self.assertEqual(
            ActivityLog.objects.filter(
                project=self.project, action=ActivityLog.Action.UPDATED
            ).count(),
            2,
        )

    def test_create_revision_rejects_blank_unauthorized_and_cross_project(self):
        blank = create_revision(self.owner, self.project, self.req, '   ')
        self.assertEqual(blank.status, 'validation_error')
        self.assertIn('content', blank.field_errors)

        denied = create_revision(self.outsider, self.project, self.req, 'Sneaky edit')
        self.assertEqual(denied.status, 'denied')

        cross = create_revision(self.owner, self.other_project, self.req, 'Wrong project')
        self.assertEqual(cross.status, 'denied')

        self.assertEqual(RequirementRevision.objects.count(), 0)

    def test_t1_accept_revision_stale_expected_version_returns_conflict_no_audit(self):
        rev1 = create_revision(self.owner, self.project, self.req, 'First draft').payload
        rev2 = create_revision(self.owner, self.project, self.req, 'Second draft').payload
        Requirement.objects.filter(pk=self.req.pk).update(version=8, current_revision=rev1)
        logs_before = ActivityLog.objects.count()

        res = accept_revision(self.founder, self.project, rev2, expected_version=7)
        self.assertEqual(res.status, 'conflict')

        self.req.refresh_from_db()
        rev1.refresh_from_db()
        rev2.refresh_from_db()
        self.assertEqual(self.req.version, 8)
        self.assertEqual(self.req.current_revision_id, rev1.pk)
        self.assertEqual(rev2.status, RequirementRevision.Status.DRAFT)
        self.assertEqual(ActivityLog.objects.count(), logs_before)

    def test_accept_revision_succeeds_and_supersedes_previous_keeping_history(self):
        rev1 = create_revision(self.owner, self.project, self.req, 'First').payload
        first_accept = accept_revision(self.founder, self.project, rev1, expected_version=0)
        self.assertEqual(first_accept.status, 'ok')
        self.req.refresh_from_db()
        rev1.refresh_from_db()
        self.assertEqual(self.req.version, 1)
        self.assertEqual(self.req.current_revision_id, rev1.pk)
        self.assertEqual(rev1.status, RequirementRevision.Status.ACCEPTED)

        rev2 = create_revision(self.owner, self.project, self.req, 'Second').payload
        second_accept = accept_revision(self.founder, self.project, rev2, expected_version=1)
        self.assertEqual(second_accept.status, 'ok')
        self.req.refresh_from_db()
        rev1.refresh_from_db()
        rev2.refresh_from_db()
        self.assertEqual(self.req.version, 2)
        self.assertEqual(self.req.current_revision_id, rev2.pk)
        self.assertEqual(rev1.status, RequirementRevision.Status.SUPERSEDED)
        self.assertEqual(rev2.status, RequirementRevision.Status.ACCEPTED)
        self.assertEqual(RequirementRevision.objects.filter(requirement=self.req).count(), 2)

    def test_th3_non_founder_owner_cannot_accept_revision(self):
        rev = create_revision(self.owner, self.project, self.req, 'Draft').payload
        res = accept_revision(self.owner, self.project, rev, expected_version=0)
        self.assertEqual(res.status, 'denied')
        self.req.refresh_from_db()
        self.assertEqual(self.req.version, 0)
        self.assertIsNone(self.req.current_revision)

    def test_m1_accept_revision_rejects_already_accepted_and_superseded(self):
        rev1 = create_revision(self.owner, self.project, self.req, 'First').payload
        rev2 = create_revision(self.owner, self.project, self.req, 'Second').payload
        self.assertEqual(accept_revision(self.founder, self.project, rev1, expected_version=0).status, 'ok')
        logs_after_v1 = ActivityLog.objects.count()

        # Already accepted revision must be rejected with no version bump or log entry
        reaccept = accept_revision(self.founder, self.project, rev1, expected_version=1)
        self.assertEqual(reaccept.status, 'validation_error')
        self.req.refresh_from_db()
        self.assertEqual(self.req.version, 1)
        self.assertEqual(ActivityLog.objects.count(), logs_after_v1)

        # Superseded revision must be rejected (no silent rollback) with no version bump or log entry
        self.assertEqual(accept_revision(self.founder, self.project, rev2, expected_version=1).status, 'ok')
        logs_after_v2 = ActivityLog.objects.count()
        rollback_try = accept_revision(self.founder, self.project, rev1, expected_version=2)
        self.assertEqual(rollback_try.status, 'validation_error')
        self.req.refresh_from_db()
        self.assertEqual(self.req.version, 2)
        self.assertEqual(self.req.current_revision_id, rev2.pk)
        self.assertEqual(ActivityLog.objects.count(), logs_after_v2)

    def test_m3_create_revision_handles_unique_collision_without_raising(self):
        from django.db import IntegrityError as DbIntegrityError

        with patch.object(
            RequirementRevision.objects,
            'create',
            side_effect=DbIntegrityError('UNIQUE constraint failed'),
        ):
            res = create_revision(self.owner, self.project, self.req, 'Competing draft')
        self.assertEqual(res.status, 'conflict')

    def test_m5_accept_revision_cross_project_denied(self):
        rev = create_revision(self.owner, self.project, self.req, 'Scoped draft').payload
        res = accept_revision(self.founder, self.other_project, rev, expected_version=0)
        self.assertEqual(res.status, 'denied')
        self.req.refresh_from_db()
        self.assertEqual(self.req.version, 0)

    def test_t2_orm_uniqueness_immutability_and_arabic_utf8(self):
        rev1 = RequirementRevision.objects.create(
            requirement=self.req,
            revision_number=1,
            content='متطلبات المشروع بالعربية',
            created_by=self.owner,
        )
        # Same parent + same number must fail
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                RequirementRevision.objects.create(
                    requirement=self.req,
                    revision_number=1,
                    content='Duplicate',
                )
        # Different parent may reuse revision_number=1
        other_req = Requirement.objects.create(
            project=self.other_project,
            key='REQ-01',
            version=0,
        )
        other_rev = RequirementRevision.objects.create(
            requirement=other_req,
            revision_number=1,
            content='Different parent',
        )
        self.assertEqual(other_rev.revision_number, 1)

        # Immutable content & delete blocked
        rev1.content = 'Mutated'
        with self.assertRaises(ValidationError):
            rev1.save()
        with self.assertRaises(ValidationError):
            rev1.delete()

        rev1.refresh_from_db()
        self.assertEqual(rev1.content, 'متطلبات المشروع بالعربية')

    def test_m2_queryset_update_blocks_immutable_fields(self):
        rev1 = RequirementRevision.objects.create(
            requirement=self.req,
            revision_number=1,
            content='Immutable content',
            created_by=self.owner,
        )
        with self.assertRaises(ValidationError):
            RequirementRevision.objects.filter(pk=rev1.pk).update(content='Tampered')
        with self.assertRaises(ValidationError):
            RequirementRevision.objects.filter(pk=rev1.pk).update(revision_number=99)
        rev1.refresh_from_db()
        self.assertEqual(rev1.content, 'Immutable content')
        self.assertEqual(rev1.revision_number, 1)


class ArchitectureDecisionContractTests(TestCase):
    def setUp(self):
        self.owner = _make_user('adr_owner', can_edit=True)
        self.project = Project.objects.create(
            title='ADR Project',
            status=Project.Status.IN_PROGRESS,
            owner=self.owner,
        )
        self.req = Requirement.objects.create(project=self.project, key='REQ-01', version=0)
        self.rev = create_revision(self.owner, self.project, self.req, 'Base scope').payload

    def test_record_and_supersede_decision_with_expected_version(self):
        d1_res = record_decision(
            self.owner,
            self.project,
            self.rev,
            title='Use SQLite initially',
            rationale='Local-first simplicity.',
        )
        self.assertEqual(d1_res.status, 'ok')
        d1 = d1_res.payload
        self.assertEqual(d1.version, 1)
        self.assertEqual(d1.status, ArchitectureDecision.Status.ACTIVE)

        # GAP-4: stale expected_version must conflict and leave d1 active with no audit row
        logs_before_stale = ActivityLog.objects.count()
        stale = supersede_decision(
            self.owner,
            self.project,
            d1,
            self.rev,
            title='Premature Postgres',
            rationale='Should conflict.',
            expected_version=99,
        )
        self.assertEqual(stale.status, 'conflict')
        d1.refresh_from_db()
        self.assertEqual(d1.status, ArchitectureDecision.Status.ACTIVE)
        self.assertEqual(ArchitectureDecision.objects.count(), 1)
        self.assertEqual(ActivityLog.objects.count(), logs_before_stale)

        # Valid supersession creates d2 and links superseded_by
        ok = supersede_decision(
            self.owner,
            self.project,
            d1,
            self.rev,
            title='Keep SQLite with atomic updates',
            rationale='Conditional UPDATE avoids lock surprises.',
            expected_version=1,
        )
        self.assertEqual(ok.status, 'ok')
        d2 = ok.payload
        d1.refresh_from_db()
        self.assertEqual(d1.status, ArchitectureDecision.Status.SUPERSEDED)
        self.assertEqual(d1.superseded_by_id, d2.pk)
        self.assertEqual(d2.status, ArchitectureDecision.Status.ACTIVE)
        self.assertEqual(d2.version, 2)

    def test_superseded_decision_requires_superseded_by(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ArchitectureDecision.objects.create(
                    project=self.project,
                    requirement_revision=self.rev,
                    title='Invalid',
                    rationale='No replacement pointer.',
                    status=ArchitectureDecision.Status.SUPERSEDED,
                    superseded_by=None,
                )

    def test_m5_decision_auth_cross_project_blank_and_stale_superseded(self):
        outsider = _make_user('adr_outsider')
        other_project = Project.objects.create(
            title='Other ADR Project', status=Project.Status.IDEA, owner=outsider
        )

        # record_decision negative cases
        self.assertEqual(
            record_decision(outsider, self.project, self.rev, 'T', 'R').status, 'denied'
        )
        self.assertEqual(
            record_decision(self.owner, other_project, self.rev, 'T', 'R').status, 'denied'
        )
        self.assertEqual(
            record_decision(self.owner, self.project, self.rev, '   ', '').status, 'validation_error'
        )

        d1 = record_decision(self.owner, self.project, self.rev, 'D1', 'Rationale 1').payload
        # supersede_decision negative cases
        self.assertEqual(
            supersede_decision(outsider, self.project, d1, self.rev, 'D2', 'R2', 1).status, 'denied'
        )
        self.assertEqual(
            supersede_decision(self.owner, other_project, d1, self.rev, 'D2', 'R2', 1).status,
            'denied',
        )
        self.assertEqual(
            supersede_decision(self.owner, self.project, d1, self.rev, ' ', ' ', 1).status,
            'validation_error',
        )

        # Supersede once, then retry with the old version (now already superseded)
        d2 = supersede_decision(self.owner, self.project, d1, self.rev, 'D2', 'R2', 1).payload
        self.assertEqual(d2.version, 2)
        logs_before = ActivityLog.objects.count()
        again = supersede_decision(self.owner, self.project, d1, self.rev, 'D3', 'R3', 1)
        self.assertEqual(again.status, 'conflict')
        self.assertEqual(ArchitectureDecision.objects.count(), 2)
        self.assertEqual(ActivityLog.objects.count(), logs_before)


class TraceabilityTransactionTests(TransactionTestCase):
    def setUp(self):
        self.founder = _make_user('tx_founder', founder=True, can_edit=True)
        self.project = Project.objects.create(
            title='TX Project',
            status=Project.Status.IN_PROGRESS,
            owner=self.founder,
        )
        self.req = Requirement.objects.create(project=self.project, key='REQ-TX', version=0)
        self.rev = create_revision(self.founder, self.project, self.req, 'TX draft').payload

    def test_t5_audit_insert_failure_rolls_back_and_skips_on_commit(self):
        noticed = []
        with patch(
            'projects.traceability.log_activity',
            side_effect=RuntimeError('Simulated audit failure'),
        ):
            with self.assertRaises(RuntimeError):
                accept_revision(
                    self.founder,
                    self.project,
                    self.rev,
                    expected_version=0,
                    on_accepted=lambda r: noticed.append(r.pk),
                )

        self.req.refresh_from_db()
        self.rev.refresh_from_db()
        self.assertEqual(self.req.version, 0)
        self.assertIsNone(self.req.current_revision)
        self.assertEqual(self.rev.status, RequirementRevision.Status.DRAFT)
        self.assertEqual(noticed, [])

    def test_t6_concurrent_accept_at_most_one_succeeds(self):
        rev_b = create_revision(self.founder, self.project, self.req, 'Competing draft').payload
        barrier = threading.Barrier(2)
        outcomes = []
        lock = threading.Lock()

        def worker(target_rev):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                res = accept_revision(self.founder, self.project, target_rev, expected_version=0)
                with lock:
                    outcomes.append(res.status)
            except OperationalError:
                with lock:
                    outcomes.append('locked')
            finally:
                close_old_connections()

        t1 = threading.Thread(target=worker, args=(self.rev,))
        t2 = threading.Thread(target=worker, args=(rev_b,))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        self.assertEqual(len(outcomes), 2)
        self.assertEqual(outcomes.count('ok'), 1, f'Expected exactly one winner, got: {outcomes}')
        self.assertIn(outcomes[0], {'ok', 'conflict', 'locked'})
        self.assertIn(outcomes[1], {'ok', 'conflict', 'locked'})

        self.req.refresh_from_db()
        self.rev.refresh_from_db()
        rev_b.refresh_from_db()
        self.assertEqual(self.req.version, 1)
        statuses = sorted([self.rev.status, rev_b.status])
        self.assertEqual(statuses, [RequirementRevision.Status.ACCEPTED, RequirementRevision.Status.DRAFT])
        winner = self.rev if self.rev.status == RequirementRevision.Status.ACCEPTED else rev_b
        self.assertEqual(self.req.current_revision_id, winner.pk)

    def test_m3_t5_audit_rollback_for_create_revision_record_and_supersede_decision(self):
        # 1. create_revision rolls back on audit failure
        revs_before = RequirementRevision.objects.count()
        with patch(
            'projects.traceability.log_activity',
            side_effect=RuntimeError('Audit boom create_revision'),
        ):
            with self.assertRaises(RuntimeError):
                create_revision(self.founder, self.project, self.req, 'Should roll back')
        self.assertEqual(RequirementRevision.objects.count(), revs_before)

        # 2. record_decision rolls back on audit failure
        adrs_before = ArchitectureDecision.objects.count()
        with patch(
            'projects.traceability.log_activity',
            side_effect=RuntimeError('Audit boom record_decision'),
        ):
            with self.assertRaises(RuntimeError):
                record_decision(self.founder, self.project, self.rev, 'Rollback ADR', 'Rationale')
        self.assertEqual(ArchitectureDecision.objects.count(), adrs_before)

        # 3. supersede_decision rolls back BOTH new ADR and old status change on audit failure
        d1 = record_decision(self.founder, self.project, self.rev, 'Keep ADR', 'Active').payload
        with patch(
            'projects.traceability.log_activity',
            side_effect=RuntimeError('Audit boom supersede_decision'),
        ):
            with self.assertRaises(RuntimeError):
                supersede_decision(
                    self.founder, self.project, d1, self.rev, 'Fail ADR', 'Should roll back', 1
                )
        d1.refresh_from_db()
        self.assertEqual(d1.status, ArchitectureDecision.Status.ACTIVE)
        self.assertIsNone(d1.superseded_by_id)
        self.assertEqual(ArchitectureDecision.objects.count(), 1)
