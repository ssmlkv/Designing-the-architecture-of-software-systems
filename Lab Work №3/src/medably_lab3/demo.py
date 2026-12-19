import argparse
import os
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

import django
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from docx import Document

if TYPE_CHECKING:
    from django.contrib.auth.models import User

    from .models import Exam, Organization


@dataclass(frozen=True)
class DemoScenario:
    employer: "User"
    employee_account: "User"
    clinic_account: "User"
    other_employer: "User"
    other_clinic_account: "User"
    exam: "Exam"
    clinic: "Organization"
    other_clinic: "Organization"


def seed_demo() -> DemoScenario:
    from .models import Employee, Exam, Membership, Organization

    def account(username, organization, role):
        user = get_user_model().objects.create_user(username=username)
        Membership.objects.create(user=user, organization=organization, role=role)
        return user

    employer_org = Organization.objects.create(
        name="ООО «Завод Пример»", kind=Organization.Kind.EMPLOYER
    )
    other_org = Organization.objects.create(
        name="ООО «Второй пример»", kind=Organization.Kind.EMPLOYER
    )
    clinic = Organization.objects.create(
        name="Медцентр «ПрофОсмотр»", kind=Organization.Kind.CLINIC
    )
    other_clinic = Organization.objects.create(
        name="Медцентр «Другой»", kind=Organization.Kind.CLINIC
    )
    employer = account("employer", employer_org, Membership.Role.EMPLOYER)
    employee_account = account("employee", employer_org, Membership.Role.EMPLOYEE)
    clinic_account = account("clinic", clinic, Membership.Role.CLINIC)
    other_employer = account("other-employer", other_org, Membership.Role.EMPLOYER)
    other_clinic_account = account("other-clinic", other_clinic, Membership.Role.CLINIC)
    employee = Employee.objects.create(
        organization=employer_org,
        account=employee_account,
        personnel_number="001",
        full_name="Алексей Примеров",
        position="Оператор станка",
        email="employee@example.test",
        email_enabled=True,
        email_confirmed=True,
    )
    exam = Exam.objects.create(
        employee=employee, kind=Exam.Kind.PMO, due_date=date(2026, 12, 15)
    )
    return DemoScenario(
        employer,
        employee_account,
        clinic_account,
        other_employer,
        other_clinic_account,
        exam,
        clinic,
        other_clinic,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Демонстрация выдачи направления в Medably"
    )
    parser.add_argument(
        "--output", type=Path, help="Сохранить сгенерированный DOCX по этому пути"
    )
    args = parser.parse_args()

    # Каждый запуск поднимает временную базу и наполняет её демонстрационными данными.
    with TemporaryDirectory(prefix="medably-lab3-") as workdir:
        os.environ["DJANGO_SETTINGS_MODULE"] = "medably_lab3.settings"
        os.environ["MEDABLY_LAB_DB"] = str(Path(workdir) / "demo.sqlite3")
        django.setup()

        from .models import AuditEvent, MailJob, Referral

        call_command("migrate", interactive=False, verbosity=0)
        scenario = seed_demo()
        client = Client()
        client.force_login(scenario.employer)
        url = reverse("issue-referral", args=[scenario.exam.pk])
        payload = {"clinic_id": scenario.clinic.pk}

        # Запрос проходит маршрут Django и выдаёт номер направления и ссылку на файл.
        issued = client.post(url, payload, content_type="application/json")
        assert issued.status_code == 201, issued.content
        data = issued.json()
        print(
            f"Первая выдача: HTTP 201, направление №{data['id']}, статус {data['status']}"
        )

        # Проверяем, что второй запрос вернул тот же номер и не создал дублей.
        repeated = client.post(url, payload, content_type="application/json")
        assert repeated.status_code == 200 and repeated.json()["id"] == data["id"]
        counts = (
            Referral.objects.count(),
            AuditEvent.objects.count(),
            MailJob.objects.count(),
        )
        assert counts == (1, 1, 1), counts
        print(
            "Повтор: HTTP 200, то же направление, одна запись аудита, одно почтовое задание"
        )

        # Сессия другой организации позволяет показать проверку доступа.
        client.force_login(scenario.other_employer)
        denied = client.post(url, payload, content_type="application/json")
        assert denied.status_code == 404
        print("Чужая организация: HTTP 404")

        client.force_login(scenario.clinic_account)
        # Открываем полученные байты как DOCX, чтобы проверить формат и содержимое.
        downloaded = client.get(data["document_url"])
        assert downloaded.status_code == 200
        docx = Document(BytesIO(downloaded.content))
        assert docx.paragraphs[0].text == "Направление на осмотр"
        print(f"Назначенная клиника получила DOCX: {len(downloaded.content)} байт")
        if args.output is not None:
            with args.output.open("xb") as file:
                file.write(downloaded.content)
            print(f"Файл: {args.output.resolve()}")


if __name__ == "__main__":
    main()
