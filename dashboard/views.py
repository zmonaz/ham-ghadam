from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.shortcuts import render

from projects.models import Task
from projects.services import visible_projects


@login_required
def index(request):
    projects = visible_projects(request.user).annotate(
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
    open_tasks = Task.objects.filter(project__in=visible_projects(request.user)).exclude(
        status=Task.Status.DONE
    )
    assigned_tasks = open_tasks.filter(assignee=request.user).select_related("project")
    return render(
        request,
        "dashboard/index.html",
        {
            "projects": projects,
            "project_count": projects.count(),
            "open_task_count": open_tasks.count(),
            "assigned_task_count": assigned_tasks.count(),
            "assigned_tasks": assigned_tasks[:10],
        },
    )
