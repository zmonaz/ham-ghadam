from django.urls import path

from . import views

app_name = "projects"

urlpatterns = [
    path("new/", views.create_project, name="create"),
    path("<int:pk>/", views.project_detail, name="detail"),
    path("<int:pk>/tasks/", views.create_task, name="create_task"),
]
