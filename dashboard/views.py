from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import render

from projects.models import Project, Task


@login_required
def index(request):
    projects = (
        Project.objects.filter(owner=request.user)
        .annotate(
            task_count=Count("tasks"),
            open_task_count=Count(
                "tasks",
                filter=Q(
                    tasks__status__in=[
                        Task.Status.TODO,
                        Task.Status.IN_PROGRESS,
                    ]
                ),
            ),
        )
    )
    return render(
        request,
        "dashboard/index.html",
        {
            "projects": projects,
            "project_count": projects.count(),
            "open_task_count": Task.objects.filter(
                project__owner=request.user
            ).exclude(status=Task.Status.DONE).count(),
        },
    )
