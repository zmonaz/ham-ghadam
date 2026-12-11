from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .forms import ProjectForm, TaskForm
from .models import Project


@login_required
def create_project(request):
    form = ProjectForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        project = form.save(commit=False)
        project.owner = request.user
        project.save()
        return redirect("projects:detail", pk=project.pk)

    return render(request, "projects/project_form.html", {"form": form})


@login_required
def project_detail(request, pk):
    project = get_object_or_404(Project, pk=pk, owner=request.user)
    task_form = TaskForm()
    return render(
        request,
        "projects/project_detail.html",
        {"project": project, "task_form": task_form},
    )


@login_required
@require_POST
def create_task(request, pk):
    project = get_object_or_404(Project, pk=pk, owner=request.user)
    form = TaskForm(request.POST)
    if form.is_valid():
        task = form.save(commit=False)
        task.project = project
        task.save()
        return redirect("projects:detail", pk=project.pk)

    return render(
        request,
        "projects/project_detail.html",
        {"project": project, "task_form": form},
    )
