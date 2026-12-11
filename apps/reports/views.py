import os

from django.conf import settings
from django.http import FileResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_field, inline_serializer
from rest_framework import generics, mixins, serializers, status, viewsets
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.catalog.models import Event
from apps.common.throttles import ExportThrottle
from apps.tenancy.permissions import TenantViewMixin

from .exports import job_id_from_token, signed_download_url
from .models import ExportJob
from .sales import sales_report
from .tasks import export_orders_csv


class SalesReportView(TenantViewMixin, generics.GenericAPIView):
    """`GET /api/reports/events/<id>/sales/` (`reports`). Foreign or unknown event: 404."""

    tenant_model = Event
    required_action = "reports"

    @extend_schema(responses=inline_serializer("SalesReport", {
        "event": serializers.DictField(), "sections": serializers.ListField(child=serializers.DictField()),
        "totals": serializers.DictField()}))
    def get(self, request, event_pk: int):
        event = self.get_queryset().filter(pk=event_pk).first()
        if event is None:
            raise NotFound()
        return Response(sales_report(event))


class ExportRequestSerializer(serializers.Serializer):
    date_from = serializers.DateField(required=False, allow_null=True)
    date_to = serializers.DateField(required=False, allow_null=True)

    def validate(self, attrs):
        if attrs.get("date_from") and attrs.get("date_to") and attrs["date_from"] > attrs["date_to"]:
            raise serializers.ValidationError({"date_to": ["Must not be before date_from."]})
        return attrs


class ExportJobSerializer(serializers.ModelSerializer):
    download_url = serializers.SerializerMethodField()

    class Meta:
        model = ExportJob
        fields = ["id", "status", "row_count", "date_from", "date_to", "created_at", "download_url"]

    @extend_schema_field(OpenApiTypes.URI)
    def get_download_url(self, job):
        return signed_download_url(job) if job.status == ExportJob.Status.DONE else None


class ExportJobViewSet(TenantViewMixin, mixins.CreateModelMixin, mixins.RetrieveModelMixin,
                       viewsets.GenericViewSet):
    """`POST /api/reports/exports/` -> 202 `{id}`; `GET .../<id>/` -> `{status, row_count, download_url}`."""

    tenant_model = ExportJob
    required_action = "reports"
    serializer_class = ExportJobSerializer

    def get_throttles(self):
        return [ExportThrottle()] if self.action == "create" else []  # only starting an export is limited

    @extend_schema(request=ExportRequestSerializer, responses={202: inline_serializer(
        "ExportJobCreated", {"id": serializers.IntegerField()})})
    def create(self, request):
        body = ExportRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        job = ExportJob.objects.create(organization=request.organization, requested_by=request.user,
                                       date_from=body.validated_data.get("date_from"),
                                       date_to=body.validated_data.get("date_to"))
        export_orders_csv.delay_on_commit(job.pk)
        return Response({"id": job.pk}, status=status.HTTP_202_ACCEPTED)


class ExportDownloadView(APIView):
    """`GET /api/reports/exports/download/<token>/`: the signed, expiring token is the credential (a browser link
    cannot send `X-Organization`). Bad, expired or foreign tokens, unfinished jobs and missing files: 404."""

    authentication_classes = []
    permission_classes = []

    @extend_schema(responses={(200, "text/csv"): OpenApiTypes.BINARY, 404: OpenApiResponse(description="Bad token")})
    def get(self, request, token: str):
        job_id = job_id_from_token(token)
        job = ExportJob.objects.filter(pk=job_id, status=ExportJob.Status.DONE).first() if job_id else None
        if job is None or not job.file_path:
            raise NotFound()
        root = os.path.realpath(settings.EXPORT_ROOT)
        path = os.path.realpath(os.path.join(root, job.file_path))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            raise NotFound()
        return FileResponse(open(path, "rb"), content_type="text/csv", as_attachment=True,
                            filename=f"orders-{job.pk}.csv")
