from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from .domain import ExamNotFound, InvalidReferral, ReferralConflict, ReferralDetails
from .models import Exam, Organization, Referral


class IssuanceStore(Protocol):
    def atomic(self) -> AbstractContextManager[None]: ...

    def lock_exam(self, exam_id: int, employer_id: int) -> Exam | None: ...

    def find_referral(self, exam_id: int) -> Referral | None: ...

    def find_clinic(self, clinic_id: int) -> Organization | None: ...

    def save_issued(
        self, exam: Exam, clinic: Organization, actor_id: int, document: bytes
    ) -> Referral: ...


class ReferralDocumentReader(Protocol):
    def find_visible(self, referral_id: int, user_id: int) -> Referral | None: ...


class DocumentRenderer(Protocol):
    def render(self, details: ReferralDetails) -> bytes:
        """Return a valid DOCX containing the supplied referral details."""
        ...


class OutboxPublisher(Protocol):
    def enqueue(self, referral: Referral, recipient: str) -> None: ...


@dataclass(frozen=True)
class IssueCommand:
    exam_id: int
    clinic_id: int
    employer_id: int
    actor_id: int


class IssueReferralService:
    def __init__(
        self, store: IssuanceStore, renderer: DocumentRenderer, outbox: OutboxPublisher
    ) -> None:
        self.store = store
        self.renderer = renderer
        self.outbox = outbox

    def issue(self, command: IssueCommand) -> tuple[Referral, bool]:
        # Фиксируем DOCX, статус, аудит и почтовое задание в одной транзакции.
        with self.store.atomic():
            exam = self.store.lock_exam(command.exam_id, command.employer_id)
            if exam is None:
                raise ExamNotFound("Запись осмотра не найдена.")

            # Повтор для той же клиники возвращает прежнее направление.
            # Другая клиника в повторном запросе приводит к конфликту.
            existing = self.store.find_referral(exam.pk)
            if existing is not None:
                if existing.clinic_id != command.clinic_id:
                    raise ReferralConflict(
                        "Направление уже выдано в другую медорганизацию."
                    )
                return existing, False

            clinic = self.store.find_clinic(command.clinic_id)
            if clinic is None:
                raise InvalidReferral("Выберите подключённую медицинскую организацию.")
            # Модель проверяет правила выдачи, а генератор получает готовые реквизиты.
            details = exam.prepare_referral(clinic)
            document = self.renderer.render(details)
            referral = self.store.save_issued(exam, clinic, command.actor_id, document)
            # По FR-10 ставим письмо в очередь при включённой доставке и подтверждённом адресе.
            recipient = exam.employee.confirmed_recipient()
            if recipient:
                self.outbox.enqueue(referral, recipient)
            return referral, True
