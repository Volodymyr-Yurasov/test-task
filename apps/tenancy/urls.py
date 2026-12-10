from rest_framework.routers import DefaultRouter

from .views import MembershipViewSet

router = DefaultRouter()
router.register("members", MembershipViewSet, basename="member")

urlpatterns = router.urls
