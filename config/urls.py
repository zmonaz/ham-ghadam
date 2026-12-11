from django.contrib import admin
from django.urls import include, path


urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("", include("pages.urls")),
    path("dashboard/", include("dashboard.urls")),
    path("projects/", include("projects.urls")),
]
