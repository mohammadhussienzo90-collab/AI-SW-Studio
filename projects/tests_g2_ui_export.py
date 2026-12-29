"""I2-04, I2-05 & T8 Red->Green Tests: Test Bar UI, Packet Preview, Accept/Rework HTTP & Offline Export."""

import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse

from .evidence import export_project, record_candidate_manifest, record_evidence
from .models import (
    ApprovalEvent,
    EvidenceRecord,
    Project,
    Requirement,
    Task,
    VerificationCase,
)
from .traceability import accept_revision, create_revision, record_decision, transition_task

User = get_user_model()


def _make_user(username, *, founder=False):
    user = User.objects.create_user(username=username, password='test-password-123!')
    if founder:
        perm = Permission.objects.get(
            content_type__app_label='projects', codename='founder_accept'
        )
        user.user_permissions.add(perm)
    return user


class G2UiAndExportTests(TestCase):
    def setUp(self):
        self.owner = _make_user('g2_owner')
        self.founder = _make_user('g2_founder', founder=True)
        self.outsider = _make_user('g2_outsider')
        self.project = Project.objects.create(
            title='مشروع الاستوديو',
            brief='وصف المشروع بالعربية',
            status=Project.Status.IN_PROGRESS,
            owner=self.owner,
        )
        self.req = Requirement.objects.create(project=self.project, key='REQ-01', version=0)
        self.rev = create_revision(
            self.owner, self.project, self.req, 'متطلبات باللغة العربية'
        ).payload
        accept_revision(self.founder, self.project, self.rev, expected_version=0)
        record_decision(
            self.owner, self.project, self.rev, title='Local SQLite', rationale='Works offline.'
        )
        self.task = Task.objects.create(
            project=self.project,
            requirement_revision=self.rev,
            title='Build Test Bar',
        )
        transition_task(self.owner, self.project, self.task, 'draft', 'ready', 1)
        transition_task(self.owner, self.project, self.task, 'ready', 'in_progress', 2)
        transition_task(self.owner, self.project, self.task, 'in_progress', 'in_review', 3)
        self.task.refresh_from_db()
        self.case = VerificationCase.objects.create(
            task=self.task, code='TC-1', expected_outcome='Renders text states', is_mandatory=True
        )

    def test_i2_04_test_bar_renders_explicit_text_states_and_packet_preview(self):
        self.client.force_login(self.owner)
        detail = self.client.get(reverse('projects:detail', args=[self.project.pk]))
        self.assertEqual(detail.status_code, 200)
        body = detail.content.decode()
        self.assertIn('id="persistent-test-bar"', body)
        self.assertIn('NEVER RUN', body)

        packet_url = f'/projects/{self.project.pk}/tasks/{self.task.pk}/packet/'
        pkt = self.client.get(packet_url)
        self.assertEqual(pkt.status_code, 200)
        self.assertContains(pkt, 'MANUAL EDITOR HANDOFF PACKET')
        self.assertContains(pkt, 'Build Test Bar')

        # Outsider denied on packet preview
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(packet_url).status_code, 403)

    def test_i2_04_founder_rework_http_endpoint_works_and_non_founder_denied(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'mod.py').write_text('a = 1\n', encoding='utf-8')
            cand = record_candidate_manifest(
                self.owner, self.project, 'cand-ui-1', ['mod.py'], repo_root=root
            ).payload
            record_evidence(
                self.owner, self.project, self.case, cand, EvidenceRecord.Outcome.PASSED, exit_code=0
            )
            rework_url = f'/projects/{self.project.pk}/tasks/{self.task.pk}/rework/'

            # Non-founder owner denied
            self.client.force_login(self.owner)
            self.assertEqual(
                self.client.post(
                    rework_url,
                    {'candidate_id': cand.pk, 'expected_version': 4, 'reason': 'Not allowed'},
                ).status_code,
                403,
            )

            # Founder succeeds
            self.client.force_login(self.founder)
            resp = self.client.post(
                rework_url,
                {'candidate_id': cand.pk, 'expected_version': 4, 'reason': 'Clarify labels'},
            )
            self.assertEqual(resp.status_code, 302)
            self.task.refresh_from_db()
            self.assertEqual(self.task.workflow_state, Task.WorkflowState.REWORK)
            self.assertEqual(ApprovalEvent.objects.filter(decision='rework').count(), 1)

    @override_settings(SECRET_KEY='export-secret-never-leak-1234567890')
    def test_i2_05_and_t8_offline_export_redacts_secrets_and_preserves_arabic_utf8(self):
        # Second project with Arabic text for T8 coverage
        p2 = Project.objects.create(
            title='المشروع الثاني',
            brief='تفاصيل عربية إضافية',
            status=Project.Status.IDEA,
            owner=self.owner,
        )
        export_url = f'/projects/{self.project.pk}/export/'

        # Outsider denied
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(export_url).status_code, 403)

        # Owner exports cleanly offline
        self.client.force_login(self.owner)
        resp = self.client.get(export_url)
        self.assertEqual(resp.status_code, 200)
        raw = resp.content.decode('utf-8')
        self.assertNotIn('export-secret-never-leak-1234567890', raw)
        self.assertNotIn('pbkdf2_sha256', raw)

        data = json.loads(raw)
        self.assertEqual(data['project']['title'], 'مشروع الاستوديو')
        self.assertEqual(data['requirements'][0]['revisions'][0]['content'], 'متطلبات باللغة العربية')
        self.assertEqual(data['decisions'][0]['title'], 'Local SQLite')
        self.assertEqual(data['tasks'][0]['title'], 'Build Test Bar')

        # Disposable SQLite backup/restore round-trip preserves both projects & Arabic UTF-8
        with TemporaryDirectory() as tmp:
            backup_path = Path(tmp) / 'backup.sqlite3'
            con = sqlite3.connect(backup_path)
            con.execute('CREATE TABLE exported (id INTEGER PRIMARY KEY, title TEXT, payload TEXT)')
            con.execute('INSERT INTO exported VALUES (?, ?, ?)', (self.project.pk, self.project.title, raw))
            p2_export = export_project(self.owner, p2).payload
            con.execute(
                'INSERT INTO exported VALUES (?, ?, ?)',
                (p2.pk, p2.title, json.dumps(p2_export, ensure_ascii=False)),
            )
            con.commit()
            rows = con.execute('SELECT title FROM exported ORDER BY id').fetchall()
            con.close()
            self.assertEqual([r[0] for r in rows], ['مشروع الاستوديو', 'المشروع الثاني'])
