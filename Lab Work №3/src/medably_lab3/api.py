from django.http import HttpResponse
from django.urls import path, reverse
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .documents import DocxReferralRenderer
from .domain import ExamNotFound, InvalidReferral, ReferralConflict
from .persistence import (
    DjangoIssuanceStore,
    DjangoOutboxPublisher,
    DjangoReferralReader,
    ReferralAccess,
)
from .services import IssueCommand, IssueReferralService, ReferralDocumentReader


class IssueInput(serializers.Serializer):
    clinic_id = serializers.IntegerField(min_value=1)


class IssueReferralView(APIView):
    access = ReferralAccess()
    # Здесь подключаем конкретные реализации к контрактам сервиса выдачи.
    service = IssueReferralService(
        DjangoIssuanceStore(), DocxReferralRenderer(), DjangoOutboxPublisher()
    )

    def post(self, request, exam_id: int) -> Response:
        # Работодателя определяем по сессии и активному членству пользователя.
        employer_id = self.access.employer_for(request.user.pk)
        if employer_id is None:
            raise PermissionDenied(
                "Выдача направления доступна ответственному работодателя."
            )

        # Осмотр указан в URL, выбранная клиника передаётся в теле JSON.
        payload = IssueInput(data=request.data)
        payload.is_valid(raise_exception=True)
        command = IssueCommand(
            exam_id=exam_id,
            clinic_id=payload.validated_data["clinic_id"],
            employer_id=employer_id,
            actor_id=request.user.pk,
        )
        try:
            referral, created = self.service.issue(command)
        except ExamNotFound as error:
            raise NotFound(str(error)) from error
        except InvalidReferral as error:
            raise ValidationError({"detail": str(error)}) from error
        except ReferralConflict as error:
            return Response({"detail": str(error)}, status=status.HTTP_409_CONFLICT)

        # При выдаче возвращаем ссылку на документ, который скачивается отдельным GET.
        return Response(
            {
                "id": referral.pk,
                "exam_id": referral.exam_id,
                "clinic_id": referral.clinic_id,
                "status": referral.exam.status,
                "document_url": reverse("referral-document", args=[referral.pk]),
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class ReferralDocumentView(APIView):
    reader: ReferralDocumentReader = DjangoReferralReader()

    def get(self, request, referral_id: int) -> HttpResponse:
        # При каждом скачивании заново проверяем доступ к направлению.
        referral = self.reader.find_visible(referral_id, request.user.pk)
        if referral is None:
            raise NotFound("Направление не найдено.")
        return HttpResponse(
            referral.document,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": f'attachment; filename="referral-{referral.pk}.docx"',
                "Cache-Control": "no-store",
            },
        )


urlpatterns = [
    path(
        "api/v1/exams/<int:exam_id>/referral/",
        IssueReferralView.as_view(),
        name="issue-referral",
    ),
    path(
        "api/v1/referrals/<int:referral_id>/document/",
        ReferralDocumentView.as_view(),
        name="referral-document",
    ),
]
