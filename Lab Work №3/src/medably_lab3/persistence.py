from django.db import transaction

from .models import AuditEvent, Exam, MailJob, Membership, Organization, Referral


# Общий запрос для выдачи и скачивания. Учитываем только активную организацию.
def active_membership(user_id: int) -> Membership | None:
    return (
        Membership.objects.select_related("organization")
        .filter(user_id=user_id, organization__is_active=True)
        .first()
    )


class ReferralAccess:
    def employer_for(self, user_id: int) -> int | None:
        membership = active_membership(user_id)
        if (
            membership is not None
            and membership.role == Membership.Role.EMPLOYER
            and membership.organization.kind == Organization.Kind.EMPLOYER
        ):
            return membership.organization_id
        return None


class DjangoIssuanceStore:
    def atomic(self):
        return transaction.atomic()

    def lock_exam(self, exam_id: int, employer_id: int) -> Exam | None:
        return (
            # Даже по известному номеру ищем осмотр только в организации работодателя.
            Exam.objects.select_for_update(of=("self",))
            .select_related("employee__organization")
            .filter(pk=exam_id, employee__organization_id=employer_id)
            .first()
        )

    def find_referral(self, exam_id: int) -> Referral | None:
        return Referral.objects.select_related("exam").filter(exam_id=exam_id).first()

    def find_clinic(self, clinic_id: int) -> Organization | None:
        return Organization.objects.filter(
            pk=clinic_id, kind=Organization.Kind.CLINIC, is_active=True
        ).first()

    def save_issued(
        self, exam: Exam, clinic: Organization, actor_id: int, document: bytes
    ) -> Referral:
        # Запись направления, смена статуса и аудит входят в транзакцию выдачи.
        referral = Referral.objects.create(
            exam=exam, clinic=clinic, issued_by_id=actor_id, document=document
        )
        exam.status = Exam.Status.REFERRED
        exam.save(update_fields=["status"])
        AuditEvent.objects.create(referral=referral, actor_id=actor_id)
        return referral


class DjangoReferralReader:
    def find_visible(self, referral_id: int, user_id: int) -> Referral | None:
        membership = active_membership(user_id)
        if membership is None:
            return None

        organization_id = membership.organization_id
        role = membership.role
        kind = membership.organization.kind
        # Ограничиваем поиск назначенной клиникой, работодателем или аккаунтом сотрудника.
        if role == Membership.Role.CLINIC and kind == Organization.Kind.CLINIC:
            scope = {"clinic_id": organization_id}
        elif role == Membership.Role.EMPLOYER and kind == Organization.Kind.EMPLOYER:
            scope = {"exam__employee__organization_id": organization_id}
        elif role == Membership.Role.EMPLOYEE and kind == Organization.Kind.EMPLOYER:
            scope = {
                "exam__employee__organization_id": organization_id,
                "exam__employee__account_id": user_id,
            }
        else:
            return None
        return Referral.objects.filter(pk=referral_id, **scope).first()


class DjangoOutboxPublisher:
    def enqueue(self, referral: Referral, recipient: str) -> None:
        # Сохраняем запись outbox, которую может обработать фоновый процесс.
        MailJob.objects.create(referral=referral, recipient=recipient)
