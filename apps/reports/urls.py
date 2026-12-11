from django.urls import path

from .views import ExportDownloadView, ExportJobViewSet, SalesReportView

urlpatterns = [
    path("events/<int:event_pk>/sales/", SalesReportView.as_view(), name="sales-report"),
    path("exports/", ExportJobViewSet.as_view({"post": "create"}), name="export-list"),
    path("exports/download/<str:token>/", ExportDownloadView.as_view(), name="export-download"),
    path("exports/<int:pk>/", ExportJobViewSet.as_view({"get": "retrieve"}), name="export-detail"),
]
