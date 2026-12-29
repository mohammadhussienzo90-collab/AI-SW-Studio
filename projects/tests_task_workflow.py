"""I2-01 Red->Green Tests: Task.workflow_state single source of truth & transition_task."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from .models import ActivityLog, Project, Task
from .traceability import add_task_dependency, transition_task

User = get_user_model()


def _make_user(username, *, founder=False):
    user = User.objects.create_user(username=username, password='test-password-123!')
    if founder:
        perm = Permission.objects.get(
            content_type__app_label='projects', codename='founder_accept'
        )
        user.user_permissions.add(perm)
    return user


class TaskWorkflowTests(TestCase):
    def setUp(self):
        self.owner = _make_user('wf_owner')
        self.founder = _make_user('wf_founder', founder=True)
        self.outsider = _make_user('wf_outsider')
        self.project = Project.objects.create(
            title='Workflow Studio',
            status=Project.Status.IN_PROGRESS,
            owner=self.owner,
        )
        self.other_project = Project.objects.create(
            title='Other Studio',
            status=Project.Status.IDEA,
            owner=self.outsider,
        )

    def test_workflow_state_is_single_source_of_truth_for_is_completed(self):
        task = Task.objects.create(project=self.project, title='Core task')
        self.assertEqual(task.workflow_state, Task.WorkflowState.DRAFT)
        self.assertFalse(task.is_completed)
        # is_completed must be a derived property, not a separate DB field
        db_field_names = {f.name for f in Task._meta.concrete_fields}
        self.assertIn('workflow_state', db_field_names)
        self.assertNotIn('is_completed', db_field_names)

        # Progress through valid transitions to accepted
        self.assertEqual(
            transition_task(self.owner, self.project, task, 'draft', 'ready', 1).status, 'ok'
        )
        self.assertEqual(
            transition_task(self.owner, self.project, task, 'ready', 'in_progress', 2).status, 'ok'
        )
        self.assertEqual(
            transition_task(self.owner, self.project, task, 'in_progress', 'in_review', 3).status, 'ok'
        )
        # Non-founder cannot accept
        denied = transition_task(self.owner, self.project, task, 'in_review', 'accepted', 4)
        self.assertEqual(denied.status, 'denied')
        # Founder accepts -> is_completed becomes True
        accepted = transition_task(self.founder, self.project, task, 'in_review', 'accepted', 4)
        self.assertEqual(accepted.status, 'ok')
        task.refresh_from_db()
        self.assertEqual(task.workflow_state, Task.WorkflowState.ACCEPTED)
        self.assertTrue(task.is_completed)

    def test_illegal_stale_cross_project_and_blocked_dependency_transitions(self):
        dep = Task.objects.create(project=self.project, title='Prerequisite')
        task = Task.objects.create(project=self.project, title='Dependent')
        foreign_dep = Task.objects.create(project=self.other_project, title='Foreign dep')

        # Cross-project dependency rejected
        cross_dep = add_task_dependency(self.owner, self.project, task, foreign_dep)
        self.assertEqual(cross_dep.status, 'denied')

        # Valid dependency added
        ok_dep = add_task_dependency(self.owner, self.project, task, dep)
        self.assertEqual(ok_dep.status, 'ok')

        # Move dependent to ready
        self.assertEqual(
            transition_task(self.owner, self.project, task, 'draft', 'ready', 1).status, 'ok'
        )
        # Cannot start while prerequisite is not accepted -> blocked
        blocked = transition_task(self.owner, self.project, task, 'ready', 'in_progress', 2)
        self.assertEqual(blocked.status, 'blocked')

        # Illegal jump draft -> accepted rejected even for founder
        illegal = transition_task(self.founder, self.project, dep, 'draft', 'accepted', 1)
        self.assertEqual(illegal.status, 'validation_error')

        # Stale version conflict rejected without audit
        logs_before = ActivityLog.objects.count()
        stale = transition_task(self.owner, self.project, task, 'ready', 'blocked', 99)
        self.assertEqual(stale.status, 'conflict')
        self.assertEqual(ActivityLog.objects.count(), logs_before)

        # Cross-project transition rejected
        cross = transition_task(self.outsider, self.project, task, 'ready', 'blocked', 2)
        self.assertEqual(cross.status, 'denied')

    def test_m6_dependency_cycle_is_rejected(self):
        a = Task.objects.create(project=self.project, title='Task A')
        b = Task.objects.create(project=self.project, title='Task B')
        c = Task.objects.create(project=self.project, title='Task C')

        self.assertEqual(add_task_dependency(self.owner, self.project, a, b).status, 'ok')
        self.assertEqual(add_task_dependency(self.owner, self.project, b, c).status, 'ok')
        logs_before = ActivityLog.objects.count()

        # Direct 2-node cycle B -> A must fail
        direct = add_task_dependency(self.owner, self.project, b, a)
        self.assertEqual(direct.status, 'validation_error')
        self.assertFalse(b.depends_on.filter(pk=a.pk).exists())

        # Indirect 3-node cycle C -> A must fail
        indirect = add_task_dependency(self.owner, self.project, c, a)
        self.assertEqual(indirect.status, 'validation_error')
        self.assertFalse(c.depends_on.filter(pk=a.pk).exists())
        self.assertEqual(ActivityLog.objects.count(), logs_before)
