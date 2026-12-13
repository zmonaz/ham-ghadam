from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, Q
from django.views.generic import ListView

from projects.models import Task
from projects.services import visible_projects


class ProjectListView(LoginRequiredMixin, ListView):
    template_name = "dashboard/index.html"
    context_object_name = "projects"

    def get_queryset(self):
        return visible_projects(self.request.user).annotate(
            task_count=Count("tasks"),
            open_task_count=Count(
                "tasks",
                filter=Q(tasks__status__in=[Task.Status.TODO, Task.Status.IN_PROGRESS]),
            ),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        user = self.request.user
        open_tasks = Task.objects.filter(project__in=visible_projects(user)).exclude(status=Task.Status.DONE)
        assigned_tasks = open_tasks.filter(assignee=user).select_related("project").defer("description")
        context.update(
            project_count=len(self.object_list),
            open_task_count=open_tasks.count(),
            assigned_task_count=assigned_tasks.count(),
            assigned_tasks=assigned_tasks[:10],
        )
        return context
