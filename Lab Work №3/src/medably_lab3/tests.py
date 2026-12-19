from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from docx import Document

from .demo import seed_demo
from .documents import DocxReferralRenderer
from .models import AuditEvent, Exam, MailJob, Membership, Referral
from .persistence import DjangoIssuanceStore, DjangoOutboxPublisher
from .services import IssueCommand, IssueReferralService


class BrandedDocxRenderer:
    """Alternative adapter used to check the DOCX contract."""

    def render(self, details) -> bytes:
        document = Document(BytesIO(DocxReferralRenderer().render(details)))
        document.sections[0].header.paragraphs[0].text = "Medably"
        output = BytesIO()
        document.save(output)
        return output.getvalue()


class ReferralTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.scenario = seed_demo()

    def setUp(self):
        self.client.force_login(self.scenario.employer)
        self.url = reverse("issue-referral", args=[self.scenario.exam.pk])

    def issue(self, clinic_id=None):
        return self.client.post(
            self.url,
            {
                "clinic_id": clinic_id
                if clinic_id is not None
                else self.scenario.clinic.pk
            },
            content_type="application/json",
        )

    def check_counts(self, expected):
        self.assertEqual(
            (
                Referral.objects.count(),
                AuditEvent.objects.count(),
                MailJob.objects.count(),
            ),
            expected,
        )

    def test_issue_through_rest_and_download_docx(self):
        response = self.issue()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], Exam.Status.REFERRED)
        self.scenario.exam.refresh_from_db()
        self.assertEqual(self.scenario.exam.status, Exam.Status.REFERRED)
        self.check_counts((1, 1, 1))
        self.assertEqual(AuditEvent.objects.get().actor_id, self.scenario.employer.pk)
        self.assertEqual(MailJob.objects.get().recipient, "employee@example.test")
        downloaded = self.client.get(response.json()["document_url"])
        self.assertEqual(downloaded.status_code, 200)
        docx = Document(BytesIO(downloaded.content))
        self.assertIn("Алексей Примеров", docx.paragraphs[1].text)
        self.assertIn("15.12.2026", docx.paragraphs[-1].text)

    # Проверяем оба вида повтора и по одной записи направления, аудита и письма.
    def test_repeat_and_conflicting_clinic(self):
        first = self.issue()
        self.assertEqual(first.status_code, 201)
        repeat = self.issue()
        self.assertEqual(repeat.status_code, 200)
        self.assertEqual(repeat.json(), first.json())
        self.assertEqual(self.issue(self.scenario.other_clinic.pk).status_code, 409)
        self.check_counts((1, 1, 1))

    def test_employer_cannot_issue_for_another_organization(self):
        self.client.force_login(self.scenario.other_employer)
        self.assertEqual(self.issue().status_code, 404)
        self.check_counts((0, 0, 0))

    def test_employee_cannot_issue(self):
        self.client.force_login(self.scenario.employee_account)
        self.assertEqual(self.issue().status_code, 403)
        self.check_counts((0, 0, 0))

    def test_download_is_scoped_to_the_participants(self):
        response = self.issue()
        self.assertEqual(response.status_code, 201)
        path = response.json()["document_url"]
        coworker = get_user_model().objects.create_user(username="coworker")
        Membership.objects.create(
            user=coworker,
            organization=self.scenario.exam.employee.organization,
            role=Membership.Role.EMPLOYEE,
        )
        for user, expected in (
            (self.scenario.employee_account, 200),
            (self.scenario.clinic_account, 200),
            (self.scenario.other_clinic_account, 404),
            (self.scenario.other_employer, 404),
            (coworker, 404),
        ):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                self.assertEqual(self.client.get(path).status_code, expected)

    def test_missing_details_prevent_issuance(self):
        employee = self.scenario.exam.employee
        employee.position = "  "
        employee.save(update_fields=["position"])
        response = self.issue()
        self.assertEqual(response.status_code, 400)
        self.assertIn("должность", response.json()["detail"])
        self.scenario.exam.refresh_from_db()
        self.assertEqual(self.scenario.exam.status, Exam.Status.PLANNED)
        self.check_counts((0, 0, 0))

    def test_no_mail_without_confirmed_recipient(self):
        employee = self.scenario.exam.employee
        employee.email_confirmed = False
        employee.save(update_fields=["email_confirmed"])
        self.assertEqual(self.issue().status_code, 201)
        self.check_counts((1, 1, 0))

    # Имитируем сбой outbox и проверяем откат направления, статуса и аудита.
    def test_outbox_failure_rolls_back_issuance(self):
        with patch.object(
            DjangoOutboxPublisher, "enqueue", side_effect=RuntimeError("outbox failure")
        ):
            with self.assertRaises(RuntimeError):
                self.issue()
        self.scenario.exam.refresh_from_db()
        self.assertEqual(self.scenario.exam.status, Exam.Status.PLANNED)
        self.check_counts((0, 0, 0))

    def test_session_post_requires_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.scenario.employer)
        response = client.post(
            self.url,
            {"clinic_id": self.scenario.clinic.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.check_counts((0, 0, 0))

    # Подставляем два генератора в один сервис и проверяем реквизиты обоих DOCX.
    def test_both_docx_renderers_have_the_same_service_contract(self):
        for renderer in (DocxReferralRenderer(), BrandedDocxRenderer()):
            with self.subTest(renderer=type(renderer).__name__):
                exam = Exam.objects.create(
                    employee=self.scenario.exam.employee,
                    kind=self.scenario.exam.kind,
                    due_date=self.scenario.exam.due_date,
                )
                service = IssueReferralService(
                    DjangoIssuanceStore(), renderer, DjangoOutboxPublisher()
                )
                referral, created = service.issue(
                    IssueCommand(
                        exam_id=exam.pk,
                        clinic_id=self.scenario.clinic.pk,
                        employer_id=exam.employee.organization_id,
                        actor_id=self.scenario.employer.pk,
                    )
                )
                self.assertTrue(created)
                docx = Document(BytesIO(referral.document))
                self.assertIn("Алексей Примеров", docx.paragraphs[1].text)
                self.assertIn("ПрофОсмотр", docx.paragraphs[5].text)
