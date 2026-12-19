from io import BytesIO

from docx import Document

from .domain import ReferralDetails


class DocxReferralRenderer:
    def render(self, details: ReferralDetails) -> bytes:
        document = Document()
        document.add_heading("Направление на осмотр", level=1)
        document.add_paragraph(f"Сотрудник — {details.employee_name}")
        document.add_paragraph(f"Табельный номер — {details.personnel_number}")
        document.add_paragraph(f"Должность — {details.position}")
        document.add_paragraph(f"Работодатель — {details.employer_name}")
        document.add_paragraph(f"Медорганизация — {details.clinic_name}")
        document.add_paragraph(f"Вид мероприятия — {details.exam_kind}")
        document.add_paragraph(f"Срок прохождения — {details.due_date:%d.%m.%Y}")
        # Собираем документ в памяти и передаём его байты сервису выдачи.
        result = BytesIO()
        document.save(result)
        return result.getvalue()
