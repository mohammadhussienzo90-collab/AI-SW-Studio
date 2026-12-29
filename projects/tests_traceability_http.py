"""HTTP/CSRF/Security Regression Tests for I1-03 (T1 UI, T3, T4, TH-2, TH-3, TH-5).

Covers:
- POST /projects/<project_id>/requirements/<req_id>/revisions/new/
- POST /projects/<project_id>/requirements/<req_id>/revisions/<rev_id>/accept/
- POST /projects/<project_id>/decisions/new/
- GET  /projects/<project_id>/ (checks escaped rev/ADR output)
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.middleware.csrf import _get_new_csrf_string
from django.test import Client, TestCase
from django.urls import reverse

from .models import ActivityLog, ArchitectureDecision, Project, Requirement, RequirementRevision
from .traceability import create_revision, record_decision

User = get_user_model()


def _make_user(username, *, founder=False, can_edit=False):
    user = User.objects.create_user(
        username=username,
        password='test-password-123!',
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


class TraceabilityHttpSecurityTests(TestCase):
    def setUp(self):
        self.alice = _make_user('alice_http', founder=True)
        self.bob = _make_user('bob_http')

        self.p1 = Project.objects.create(
            title='Alice Studio Project',
            brief='Owner P1',
            status=Project.Status.IN_PROGRESS,
            owner=self.alice,
        )
        self.p2 = Project.objects.create(
            title='Bob Studio Project',
            brief='Owner P2',
            status=Project.Status.IN_PROGRESS,
            owner=self.bob,
        )
        self.r1 = Requirement.objects.create(project=self.p1, key='REQ-01', version=0)
        self.r2 = Requirement.objects.create(project=self.p2, key='REQ-01', version=0)

        self.draft_url = f'/projects/{self.p1.pk}/requirements/{self.r1.pk}/revisions/new/'
        self.adr_url = f'/projects/{self.p1.pk}/decisions/new/'
        self.detail_url = reverse('projects:detail', args=[self.p1.pk])

    def test_t3_cross_project_post_and_forged_owner_blocked_while_valid_owner_succeeds(self):
        # Bob attempts cross-project revision draft on P1 with forged owner
        self.client.force_login(self.bob)
        bob_resp = self.client.post(
            self.draft_url,
            {
                'content': 'Unauthorized cross-project revision',
                'owner': self.bob.pk,
                'project': self.p2.pk,
            },
        )
        self.assertEqual(bob_resp.status_code, 403)
        self.assertEqual(RequirementRevision.objects.filter(requirement=self.r1).count(), 0)

        # Valid owner Alice must succeed
        self.client.force_login(self.alice)
        alice_resp = self.client.post(
            self.draft_url,
            {'content': 'Authorized owner revision'},
        )
        self.assertEqual(alice_resp.status_code, 302)
        self.assertEqual(RequirementRevision.objects.filter(requirement=self.r1).count(), 1)

    def test_t4_csrf_enforced_missing_token_rejected_and_valid_token_succeeds(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.alice)

        # Missing CSRF token must be rejected with 403 on draft, accept, and ADR endpoints
        missing_resp = csrf_client.post(
            self.draft_url,
            {'content': 'No CSRF token'},
        )
        self.assertEqual(missing_resp.status_code, 403)

        rev = create_revision(self.alice, self.p1, self.r1, 'CSRF accept target').payload
        accept_url = f'/projects/{self.p1.pk}/requirements/{self.r1.pk}/revisions/{rev.pk}/accept/'
        self.assertEqual(csrf_client.post(accept_url, {'expected_version': 0}).status_code, 403)
        self.assertEqual(
            csrf_client.post(
                self.adr_url,
                {'requirement_revision': rev.pk, 'title': 'No CSRF', 'rationale': 'Blocked'},
            ).status_code,
            403,
        )

        # Valid CSRF token must succeed
        token = _get_new_csrf_string()
        csrf_client.cookies['csrftoken'] = token
        valid_resp = csrf_client.post(
            self.draft_url,
            {'content': 'Valid CSRF revision', 'csrfmiddlewaretoken': token},
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(valid_resp.status_code, 302)
        self.assertEqual(RequirementRevision.objects.filter(requirement=self.r1).count(), 2)

    def test_th2_forged_actor_owner_and_created_by_ignored(self):
        self.client.force_login(self.alice)
        resp = self.client.post(
            self.draft_url,
            {
                'content': 'Check server-derived actor',
                'actor': self.bob.pk,
                'owner': self.bob.pk,
                'created_by': self.bob.pk,
            },
        )
        self.assertEqual(resp.status_code, 302)
        rev = RequirementRevision.objects.get(requirement=self.r1)
        self.assertEqual(rev.created_by, self.alice)
        log = ActivityLog.objects.filter(project=self.p1).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.actor, self.alice)

    def test_t1_ui_stale_accept_shows_conflict_alert_and_retains_draft(self):
        rev1 = create_revision(self.alice, self.p1, self.r1, 'Tab A accepted text').payload
        rev2 = create_revision(self.alice, self.p1, self.r1, 'Tab B draft text kept').payload
        accept_url = (
            f'/projects/{self.p1.pk}/requirements/{self.r1.pk}/revisions/{{}}/accept/'
        )
        self.client.force_login(self.alice)

        # Tab A accepts at version 0 -> version becomes 1
        first = self.client.post(accept_url.format(rev1.pk), {'expected_version': 0})
        self.assertEqual(first.status_code, 302)

        # Tab B still believes version 0 -> must see conflict, not a silent redirect
        stale = self.client.post(accept_url.format(rev2.pk), {'expected_version': 0})
        self.assertEqual(
            stale.status_code,
            409,
            msg='Expected stale accept to re-render detail page with HTTP 409 Conflict.',
        )
        body = stale.content.decode()
        self.assertIn('role="alert"', body)
        self.assertIn('CONFLICT', body)
        self.assertIn('Expected version 0', body)
        self.assertIn('Tab B draft text kept', body)

        self.r1.refresh_from_db()
        rev2.refresh_from_db()
        self.assertEqual(self.r1.version, 1)
        self.assertEqual(self.r1.current_revision_id, rev1.pk)
        self.assertEqual(rev2.status, RequirementRevision.Status.DRAFT)

    def test_th5_xss_payloads_in_revision_and_adr_are_auto_escaped(self):
        xss_rev = "<script>alert('rev-xss')</script>"
        xss_adr = '<img src=x onerror=alert("adr-xss")>'
        rev = create_revision(self.alice, self.p1, self.r1, xss_rev).payload
        record_decision(
            self.alice,
            self.p1,
            rev,
            title='ADR XSS Check',
            rationale=xss_adr,
        )
        self.client.force_login(self.alice)
        resp = self.client.get(self.detail_url)
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()

        self.assertNotIn(xss_rev, body)
        self.assertNotIn(xss_adr, body)
        self.assertIn(
            '&lt;script&gt;alert(&#x27;rev-xss&#x27;)&lt;/script&gt;',
            body,
            msg='Expected escaped requirement revision content to render on project detail page.',
        )
        self.assertIn(
            '&lt;img src=x onerror=alert(&quot;adr-xss&quot;)&gt;',
            body,
            msg='Expected escaped ADR rationale content to render on project detail page.',
        )

    def test_m5_th3_non_founder_owner_http_accept_returns_403(self):
        rev = create_revision(self.bob, self.p2, self.r2, 'Bob own draft').payload
        accept_url = f'/projects/{self.p2.pk}/requirements/{self.r2.pk}/revisions/{rev.pk}/accept/'
        self.client.force_login(self.bob)
        resp = self.client.post(accept_url, {'expected_version': 0})
        self.assertEqual(resp.status_code, 403)
        self.r2.refresh_from_db()
        self.assertEqual(self.r2.version, 0)
        self.assertIsNone(self.r2.current_revision)

    def test_m5_requirement_create_surfaces_create_revision_failure(self):
        from unittest.mock import patch
        from .traceability import ServiceResult

        self.client.force_login(self.alice)
        with patch(
            'projects.views.create_revision',
            return_value=ServiceResult('conflict', message='Concurrent draft conflict'),
        ):
            resp = self.client.post(
                reverse('projects:requirement_create', args=[self.p1.pk]),
                {'key': 'REQ-M5-ERR', 'content': 'Initial draft'},
                follow=True,
            )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Concurrent draft conflict')
        self.assertNotContains(resp, "Created requirement 'REQ-M5-ERR'.")

    def test_t1_and_m1_stale_duplicate_accept_returns_409_while_current_version_reaccept_is_rejected(self):
        rev1 = create_revision(self.alice, self.p1, self.r1, 'Same revision in two tabs').payload
        accept_url = f'/projects/{self.p1.pk}/requirements/{self.r1.pk}/revisions/{rev1.pk}/accept/'
        self.client.force_login(self.alice)

        # Tab 1 accepts rev1 at expected_version=0 -> 302, version becomes 1
        ok_resp = self.client.post(accept_url, {'expected_version': 0})
        self.assertEqual(ok_resp.status_code, 302)

        # Tab 2 posts the SAME rev1 with stale expected_version=0 -> MUST return HTTP 409 Conflict
        stale_resp = self.client.post(accept_url, {'expected_version': 0})
        self.assertEqual(stale_resp.status_code, 409)

        # Posting already-accepted rev1 with CURRENT expected_version=1 -> M1 validation error (302, no version bump)
        reaccept_resp = self.client.post(accept_url, {'expected_version': 1}, follow=True)
        self.assertEqual(reaccept_resp.status_code, 200)
        self.assertContains(reaccept_resp, 'Only draft revisions can be accepted')
        self.r1.refresh_from_db()
        self.assertEqual(self.r1.version, 1)
