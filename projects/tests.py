from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import ActivityLog, Project, ProjectTemplate, Tag, Task

User = get_user_model()


def create_user_with_perms(username, perm_codenames=(), is_superuser=False):
    user = User.objects.create_user(
        username=username,
        password='test-password-123!',
        is_superuser=is_superuser,
    )
    if perm_codenames:
        perms = Permission.objects.filter(
            content_type__app_label='projects',
            codename__in=perm_codenames,
        )
        user.user_permissions.add(*perms)
    return user


class ProjectEditTests(TestCase):
    def setUp(self):
        self.owner = create_user_with_perms('owner')
        self.client.force_login(self.owner)
        self.tag = Tag.objects.create(name='Web')
        self.project = Project.objects.create(
            title='Original Studio App',
            brief='Initial brief.',
            status=Project.Status.IN_PROGRESS,
            due_date=timezone.localdate() + timedelta(days=5),
            owner=self.owner,
        )
        self.project.tags.add(self.tag)
        self.edit_url = reverse('projects:edit', args=[self.project.pk])
        self.home_url = reverse('projects:home')

    def test_dashboard_includes_edit_link_for_project(self):
        response = self.client.get(self.home_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{self.edit_url}"')
        self.assertContains(response, 'Edit')

    def test_edit_form_is_prefilled_with_current_values(self):
        response = self.client.get(self.edit_url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'projects/project_form.html')
        self.assertTrue(response.context['is_edit'])
        self.assertEqual(response.context['form'].instance, self.project)
        self.assertContains(response, 'Original Studio App')
        self.assertContains(response, 'Initial brief.')
        self.assertContains(response, '<option value="in_progress" selected>')

    def test_valid_edit_updates_existing_project_without_duplicate(self):
        response = self.client.post(
            self.edit_url,
            {
                'title': 'Updated Studio App',
                'brief': 'Updated brief.',
                'status': Project.Status.COMPLETED,
                'due_date': '',
                'tags': [self.tag.pk],
                'new_tags': 'AI, Internal',
            },
            follow=True,
        )
        self.assertRedirects(response, self.home_url)
        self.assertEqual(Project.objects.count(), 1)

        self.project.refresh_from_db()
        self.assertEqual(self.project.title, 'Updated Studio App')
        self.assertEqual(self.project.brief, 'Updated brief.')
        self.assertEqual(self.project.status, Project.Status.COMPLETED)
        self.assertIsNone(self.project.due_date)
        self.assertEqual(
            set(self.project.tags.values_list('name', flat=True)),
            {'Web', 'AI', 'Internal'},
        )

        self.assertContains(response, 'Updated Studio App')
        self.assertNotContains(response, 'Original Studio App')
        self.assertEqual(response.context['counts']['completed'], 1)
        self.assertEqual(response.context['counts']['in_progress'], 0)

        log = ActivityLog.objects.filter(
            project=self.project, action=ActivityLog.Action.UPDATED
        ).first()
        self.assertIsNotNone(log)
        self.assertIn('Status changed from In Progress to Completed', log.summary)
        self.assertEqual(log.actor, self.owner)

    def test_invalid_edit_reuses_validation_and_does_not_overwrite(self):
        response = self.client.post(
            self.edit_url,
            {
                'title': '   ',
                'brief': 'Should not save.',
                'status': 'invalid_status',
            },
        )
        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('title', form.errors)
        self.assertIn('status', form.errors)
        self.assertTrue(response.context['is_edit'])

        self.project.refresh_from_db()
        self.assertEqual(self.project.title, 'Original Studio App')
        self.assertEqual(self.project.brief, 'Initial brief.')
        self.assertEqual(self.project.status, Project.Status.IN_PROGRESS)
        self.assertEqual(Project.objects.count(), 1)

    def test_edit_nonexistent_project_returns_404(self):
        response = self.client.get(reverse('projects:edit', args=[9999]))
        self.assertEqual(response.status_code, 404)


class ProjectDetailSearchFilterSortTests(TestCase):
    def setUp(self):
        self.user = create_user_with_perms('creator', ('add_project',))
        self.client.force_login(self.user)
        self.tag_ai = Tag.objects.create(name='AI')
        self.tag_ops = Tag.objects.create(name='Ops')
        today = timezone.localdate()

        self.p_alpha = Project.objects.create(
            title='Alpha Assistant',
            brief='Build a chatbot helper.',
            status=Project.Status.IN_PROGRESS,
            due_date=today + timedelta(days=10),
        )
        self.p_alpha.tags.add(self.tag_ai)

        self.p_beta = Project.objects.create(
            title='Beta Pipeline',
            brief='Automate deployment workflows.',
            status=Project.Status.COMPLETED,
            due_date=today + timedelta(days=2),
        )
        self.p_beta.tags.add(self.tag_ops)

        self.p_gamma = Project.objects.create(
            title='Gamma Notes',
            brief='Internal AI research archive.',
            status=Project.Status.IDEA,
            due_date=None,
        )

    def test_dashboard_titles_link_to_detail_pages(self):
        response = self.client.get(reverse('projects:home'))
        self.assertEqual(response.status_code, 200)
        detail_url = reverse('projects:detail', args=[self.p_alpha.pk])
        self.assertContains(response, f'href="{detail_url}"')

        detail_resp = self.client.get(detail_url)
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, 'Alpha Assistant')
        self.assertContains(detail_resp, 'Build a chatbot helper.')
        self.assertContains(detail_resp, 'AI')

    def test_search_across_title_and_brief(self):
        r_title = self.client.get(reverse('projects:home'), {'q': 'Beta'})
        titles = [item['project'].title for item in r_title.context['project_items']]
        self.assertEqual(titles, ['Beta Pipeline'])

        r_brief = self.client.get(reverse('projects:home'), {'q': 'chatbot'})
        titles = [item['project'].title for item in r_brief.context['project_items']]
        self.assertEqual(titles, ['Alpha Assistant'])

        r_both = self.client.get(reverse('projects:home'), {'q': 'AI'})
        titles = [item['project'].title for item in r_both.context['project_items']]
        self.assertEqual(titles, ['Gamma Notes'])

    def test_status_filter_and_tag_filter(self):
        r_active = self.client.get(reverse('projects:home'), {'status': 'active'})
        titles = {item['project'].title for item in r_active.context['project_items']}
        self.assertEqual(titles, {'Alpha Assistant', 'Gamma Notes'})

        r_completed = self.client.get(reverse('projects:home'), {'status': 'completed'})
        titles = [item['project'].title for item in r_completed.context['project_items']]
        self.assertEqual(titles, ['Beta Pipeline'])

        r_tag = self.client.get(reverse('projects:home'), {'tag': self.tag_ai.slug})
        titles = [item['project'].title for item in r_tag.context['project_items']]
        self.assertEqual(titles, ['Alpha Assistant'])

    def test_sorting_options(self):
        r_title = self.client.get(reverse('projects:home'), {'sort': 'title'})
        titles = [item['project'].title for item in r_title.context['project_items']]
        self.assertEqual(titles, ['Alpha Assistant', 'Beta Pipeline', 'Gamma Notes'])

        r_due = self.client.get(reverse('projects:home'), {'sort': 'due_soon'})
        titles = [item['project'].title for item in r_due.context['project_items']]
        self.assertEqual(titles, ['Beta Pipeline', 'Alpha Assistant', 'Gamma Notes'])

    def test_create_assigns_owner_tags_due_date_and_logs_activity(self):
        self.client.force_login(self.user)
        due = timezone.localdate() + timedelta(days=7)
        response = self.client.post(
            reverse('projects:create'),
            {
                'title': 'Delta Portal',
                'brief': 'New client portal.',
                'status': Project.Status.IDEA,
                'due_date': due.isoformat(),
                'tags': [self.tag_ai.pk],
                'new_tags': 'Client, ai',  # duplicate case-insensitive tag ignored
            },
            follow=True,
        )
        self.assertRedirects(response, reverse('projects:home'))
        project = Project.objects.get(title='Delta Portal')
        self.assertEqual(project.owner, self.user)
        self.assertEqual(project.due_date, due)
        self.assertEqual(
            set(project.tags.values_list('name', flat=True)), {'AI', 'Client'}
        )
        self.assertTrue(
            ActivityLog.objects.filter(
                project=project, action=ActivityLog.Action.CREATED
            ).exists()
        )


class DueDateReminderTests(TestCase):
    def test_overdue_and_due_soon_reminders_exclude_completed_and_archived(self):
        self.client.force_login(create_user_with_perms('reminder_viewer'))
        today = timezone.localdate()
        overdue = Project.objects.create(
            title='Overdue App',
            status=Project.Status.IN_PROGRESS,
            due_date=today - timedelta(days=2),
        )
        soon = Project.objects.create(
            title='Soon App',
            status=Project.Status.IDEA,
            due_date=today + timedelta(days=2),
        )
        Project.objects.create(
            title='Later App',
            status=Project.Status.IN_PROGRESS,
            due_date=today + timedelta(days=10),
        )
        Project.objects.create(
            title='Done Past Due',
            status=Project.Status.COMPLETED,
            due_date=today - timedelta(days=5),
        )
        Project.objects.create(
            title='Archived Past Due',
            status=Project.Status.ARCHIVED,
            due_date=today - timedelta(days=5),
        )

        response = self.client.get(reverse('projects:home'))
        self.assertEqual(response.context['overdue_projects'], [overdue])
        self.assertEqual(response.context['due_soon_projects'], [soon])
        self.assertContains(response, 'Overdue (1)')
        self.assertContains(response, 'Due Soon (1)')


class ProjectTaskTests(TestCase):
    def setUp(self):
        self.owner = create_user_with_perms('taskowner')
        self.founder = create_user_with_perms('taskfounder', ('founder_accept',))
        self.client.force_login(self.owner)
        self.project = Project.objects.create(
            title='Checklist Project',
            status=Project.Status.IN_PROGRESS,
            owner=self.owner,
        )
        self.detail_url = reverse('projects:detail', args=[self.project.pk])

    def test_add_toggle_and_delete_task_with_activity_history(self):
        # Add
        resp = self.client.post(
            reverse('projects:task_add', args=[self.project.pk]),
            {'title': 'Write specs'},
            follow=True,
        )
        self.assertRedirects(resp, self.detail_url)
        task = Task.objects.get(project=self.project, title='Write specs')
        self.assertFalse(task.is_completed)

        # Non-founder cannot toggle acceptance
        self.assertEqual(
            self.client.post(
                reverse('projects:task_toggle', args=[self.project.pk, task.pk])
            ).status_code,
            403,
        )

        # Founder cannot bypass acceptance gate via task_toggle when task is not accepted
        self.client.force_login(self.founder)
        resp = self.client.post(
            reverse('projects:task_toggle', args=[self.project.pk, task.pk]),
            follow=True,
        )
        self.assertRedirects(resp, self.detail_url)
        task.refresh_from_db()
        self.assertFalse(task.is_completed)

        # Once accepted, dashboard shows 1/1 and founder may reopen via task_toggle
        Task.objects.filter(pk=task.pk).update(workflow_state=Task.WorkflowState.ACCEPTED)
        dash = self.client.get(reverse('projects:home'))
        self.assertContains(dash, 'Tasks 1/1')

        self.client.post(
            reverse('projects:task_toggle', args=[self.project.pk, task.pk])
        )
        task.refresh_from_db()
        self.assertFalse(task.is_completed)

        # Owner deletes
        self.client.force_login(self.owner)
        self.client.post(
            reverse('projects:task_delete', args=[self.project.pk, task.pk])
        )
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())

        actions = set(
            ActivityLog.objects.filter(project=self.project).values_list(
                'action', flat=True
            )
        )
        self.assertEqual(
            actions,
            {
                ActivityLog.Action.TASK_ADDED,
                ActivityLog.Action.TASK_REOPENED,
                ActivityLog.Action.TASK_DELETED,
            },
        )


class ArchiveRestoreTests(TestCase):
    def setUp(self):
        self.owner = create_user_with_perms('archiver')
        self.client.force_login(self.owner)
        self.project = Project.objects.create(
            title='Studio Archive Test',
            status=Project.Status.IN_PROGRESS,
            owner=self.owner,
        )

    def test_archive_and_restore_preserve_previous_status(self):
        archive_url = reverse('projects:archive', args=[self.project.pk])
        restore_url = reverse('projects:restore', args=[self.project.pk])

        # GET rejected safely
        self.assertEqual(self.client.get(archive_url).status_code, 405)
        self.assertEqual(self.client.get(restore_url).status_code, 405)

        # Archive
        resp = self.client.post(archive_url, follow=True)
        self.assertRedirects(resp, reverse('projects:home'))
        self.project.refresh_from_db()
        self.assertEqual(self.project.status, Project.Status.ARCHIVED)
        self.assertEqual(self.project.previous_status, Project.Status.IN_PROGRESS)

        # Restore
        resp = self.client.post(restore_url, follow=True)
        self.assertRedirects(resp, reverse('projects:home'))
        self.project.refresh_from_db()
        self.assertEqual(self.project.status, Project.Status.IN_PROGRESS)
        self.assertEqual(self.project.previous_status, '')

        actions = list(
            ActivityLog.objects.filter(project=self.project).values_list(
                'action', flat=True
            )
        )
        self.assertIn(ActivityLog.Action.ARCHIVED, actions)
        self.assertIn(ActivityLog.Action.RESTORED, actions)


class ProjectTemplateTests(TestCase):
    def setUp(self):
        self.admin = create_user_with_perms('tpladmin', is_superuser=True)
        self.client.force_login(self.admin)

    def test_create_use_and_delete_template(self):
        resp = self.client.post(
            reverse('projects:template_create'),
            {
                'name': 'Web MVP',
                'description': 'Starter template for web MVPs.',
                'default_brief': 'MVP scope and milestones.',
                'default_status': Project.Status.IN_PROGRESS,
                'starter_tasks': 'Discovery notes\nWireframes\nDeploy preview\n',
                'new_tags': 'MVP, Web',
            },
            follow=True,
        )
        self.assertRedirects(resp, reverse('projects:template_list'))
        tpl = ProjectTemplate.objects.get(name='Web MVP')
        self.assertEqual(tpl.get_task_titles(), ['Discovery notes', 'Wireframes', 'Deploy preview'])

        # GET create form with template pre-fills defaults
        create_url = reverse('projects:create')
        form_resp = self.client.get(create_url, {'template': tpl.pk})
        self.assertEqual(form_resp.status_code, 200)
        self.assertContains(form_resp, 'MVP scope and milestones.')
        self.assertContains(form_resp, '3 starter task(s) will be created')

        # POST saves project and starter tasks
        save_resp = self.client.post(
            create_url,
            {
                'template_id': tpl.pk,
                'title': 'Client MVP One',
                'brief': 'MVP scope and milestones.',
                'status': Project.Status.IN_PROGRESS,
                'tags': list(tpl.tags.values_list('pk', flat=True)),
            },
            follow=True,
        )
        self.assertRedirects(save_resp, reverse('projects:home'))
        project = Project.objects.get(title='Client MVP One')
        self.assertEqual(
            list(project.tasks.values_list('title', flat=True)),
            ['Discovery notes', 'Wireframes', 'Deploy preview'],
        )

        # Deleting template leaves existing project untouched
        del_resp = self.client.post(
            reverse('projects:template_delete', args=[tpl.pk]), follow=True
        )
        self.assertRedirects(del_resp, reverse('projects:template_list'))
        self.assertFalse(ProjectTemplate.objects.filter(pk=tpl.pk).exists())
        self.assertTrue(Project.objects.filter(pk=project.pk).exists())


class PermissionsTests(TestCase):
    def setUp(self):
        self.owner = create_user_with_perms('alice')
        self.other = create_user_with_perms('bob')
        self.editor = create_user_with_perms(
            'editor', ('add_project', 'change_project', 'archive_project', 'manage_templates')
        )
        self.project = Project.objects.create(
            title='Alice Project',
            status=Project.Status.IDEA,
            owner=self.owner,
        )

    def test_anonymous_user_redirected_to_login_on_mutations(self):
        for url in [
            reverse('projects:create'),
            reverse('projects:edit', args=[self.project.pk]),
            reverse('projects:template_create'),
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302)
            self.assertIn(reverse('login'), resp['Location'])

        post_resp = self.client.post(reverse('projects:archive', args=[self.project.pk]))
        self.assertEqual(post_resp.status_code, 302)
        self.assertIn(reverse('login'), post_resp['Location'])

    def test_non_owner_without_permission_gets_403(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse('projects:create')).status_code, 403)
        self.assertEqual(
            self.client.get(reverse('projects:edit', args=[self.project.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('projects:archive', args=[self.project.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse('projects:task_add', args=[self.project.pk]), {'title': 'Nope'}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse('projects:template_create')).status_code, 403
        )

    def test_user_with_explicit_permissions_allowed(self):
        self.client.force_login(self.editor)
        self.assertEqual(self.client.get(reverse('projects:create')).status_code, 200)
        self.assertEqual(
            self.client.get(reverse('projects:edit', args=[self.project.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(reverse('projects:archive', args=[self.project.pk])).status_code,
            302,
        )
        self.assertEqual(
            self.client.get(reverse('projects:template_create')).status_code, 200
        )


class DashboardAccessibilityAndLayoutTests(TestCase):
    @override_settings(DEBUG=True, ALLOW_ANONYMOUS_LOCAL_READ=True)
    def test_dashboard_exposes_accessible_reorderable_collapsible_sections(self):
        response = self.client.get(reverse('projects:home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Skip to main content')
        self.assertContains(response, 'id="dashboard-sections"')
        self.assertContains(response, 'id="reset-dashboard-layout"')
        self.assertContains(response, 'dashboard.js')
        self.assertContains(response, 'styles.css')
        for section_id in ('summary', 'reminders', 'projects', 'templates', 'activity'):
            self.assertContains(response, f'data-section-id="{section_id}"')
            self.assertContains(response, f'aria-controls="content-{section_id}"')
        self.assertContains(response, 'data-action="move-up"')
        self.assertContains(response, 'data-action="move-down"')
        self.assertContains(response, 'data-action="toggle-collapse"')
        self.assertContains(response, 'aria-expanded="true"')
