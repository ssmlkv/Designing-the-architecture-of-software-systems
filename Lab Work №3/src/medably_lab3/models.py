from django.conf import settings
from django.db import models

from .domain import InvalidReferral, ReferralConflict, ReferralDetails


class Organization(models.Model):
    class Kind(models.TextChoices):
        EMPLOYER = "employer", "Работодатель"
        CLINIC = "clinic", "Медорганизация"

    name = models.CharField(max_length=120)
    kind = models.CharField(max_length=12, choices=Kind.choices)
    is_active = models.BooleanField(default=True)


class Membership(models.Model):
    class Role(models.TextChoices):
        EMPLOYER = "employer", "Ответственный от работодателя"
        CLINIC = "clinic", "Представитель медорганизации"
        EMPLOYEE = "employee", "Сотрудник"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    role = models.CharField(max_length=12, choices=Role.choices)


class Employee(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    account = models.OneToOneField(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    personnel_number = models.CharField(max_length=32)
    full_name = models.CharField(max_length=160)
    position = models.CharField(max_length=100)
    email = models.EmailField(blank=True)
    email_enabled = models.BooleanField(default=False)
    email_confirmed = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "personnel_number"],
                name="employee_number_per_organization",
            ),
        ]

    def confirmed_recipient(self) -> str:
        # Непустой адрес разрешает сервису создать почтовое задание.
        if self.email_enabled and self.email_confirmed:
            return self.email.strip()
        return ""


class Exam(models.Model):
    class Kind(models.TextChoices):
        PMO = "pmo", "ПМО"
        OPO = "opo", "ОПО"

    class Status(models.TextChoices):
        PLANNED = "planned", "Запланирован"
        REFERRED = "referred", "Направлен"
        COMPLETED = "completed", "Пройден"

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT)
    kind = models.CharField(max_length=3, choices=Kind.choices)
    due_date = models.DateField()
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PLANNED
    )

    def prepare_referral(self, clinic: Organization) -> ReferralDetails:
        # Первую выдачу допускаем только для запланированного осмотра.
        if self.status != self.Status.PLANNED:
            raise ReferralConflict(
                "Направление можно выдать по запланированному осмотру."
            )
        employee = self.employee
        details = ReferralDetails(
            employee_name=employee.full_name.strip(),
            personnel_number=employee.personnel_number.strip(),
            position=employee.position.strip(),
            employer_name=employee.organization.name.strip(),
            clinic_name=clinic.name.strip(),
            exam_kind=self.get_kind_display(),
            due_date=self.due_date,
        )
        # Проверяем обязательные реквизиты до генерации файла.
        required = {
            "ФИО": details.employee_name,
            "табельный номер": details.personnel_number,
            "должность": details.position,
            "работодатель": details.employer_name,
            "медорганизация": details.clinic_name,
        }
        missing = [label for label, value in required.items() if not value]
        if missing:
            raise InvalidReferral(
                "Нужно заполнить реквизиты: " + ", ".join(missing) + "."
            )
        return details


class Referral(models.Model):
    # Уникальный exam_id закрепляет правило «один осмотр — одно направление».
    exam = models.OneToOneField(Exam, on_delete=models.PROTECT)
    clinic = models.ForeignKey(Organization, on_delete=models.PROTECT)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    issued_at = models.DateTimeField(auto_now_add=True)
    # Байты готового DOCX хранятся в базе и отдаются при скачивании.
    document = models.BinaryField()


class AuditEvent(models.Model):
    referral = models.OneToOneField(Referral, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=32, default="referral_issued")
    occurred_at = models.DateTimeField(auto_now_add=True)


class MailJob(models.Model):
    referral = models.OneToOneField(Referral, on_delete=models.PROTECT)
    recipient = models.EmailField()
    created_at = models.DateTimeField(auto_now_add=True)
