from django.urls import path

from . import views

app_name = "projects"

urlpatterns = [
    path("new/", views.ProjectCreateView.as_view(), name="create"),
    path("<int:pk>/", views.ProjectDetailView.as_view(), name="detail"),
    path("<int:pk>/edit/", views.ProjectUpdateView.as_view(), name="edit"),
    path("<int:pk>/delete/", views.ProjectDeleteView.as_view(), name="delete"),
    path("<int:pk>/gantt/", views.gantt, name="gantt"),
    path("<int:pk>/gantt/print/", views.gantt_print, name="gantt_print"),
    path("<int:pk>/gantt/pdf/", views.gantt_pdf, name="gantt_pdf"),
    path("<int:pk>/tasks/", views.create_task, name="create_task"),
    path("<int:pk>/tasks/<int:task_pk>/", views.task_detail, name="task_detail"),
    path("<int:pk>/tasks/<int:task_pk>/comments/", views.add_comment, name="add_comment"),
    path("<int:pk>/tasks/<int:task_pk>/edit/", views.edit_task, name="edit_task"),
    path(
        "<int:pk>/tasks/<int:task_pk>/status/",
        views.update_task_status,
        name="update_task_status",
    ),
    path("<int:pk>/members/", views.add_member, name="add_member"),
    path(
        "<int:pk>/members/<int:membership_pk>/remove/",
        views.remove_member,
        name="remove_member",
    ),
]
