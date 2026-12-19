from dataclasses import dataclass
from datetime import date


class IssuanceError(Exception):
    """Request rejected by a rule of the referral scenario."""


class ExamNotFound(IssuanceError):
    pass


class InvalidReferral(IssuanceError):
    pass


class ReferralConflict(IssuanceError):
    pass


# Передаём генератору неизменяемые реквизиты, собранные моделью осмотра.
@dataclass(frozen=True)
class ReferralDetails:
    employee_name: str
    personnel_number: str
    position: str
    employer_name: str
    clinic_name: str
    exam_kind: str
    due_date: date
