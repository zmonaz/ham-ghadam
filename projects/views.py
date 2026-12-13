from datetime import timedelta
from math import ceil

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST, require_safe
from persiantools import digits

from .forms import CommentForm, ProjectForm, ProjectMemberForm, TaskForm
from .models import Project, ProjectMember, Task
from .services import (
    add_project_member,
    build_gantt_data,
    change_task_status,
    create_project_task,
    create_project_with_owner,
    create_task_comment,
    is_project_admin,
    remove_project_member,
    update_project_task,
    visible_projects,
)


def _get_project(user, pk):
    return get_object_or_404(visible_projects(user), pk=pk)


def _project_context(project, user, task_form=None):
    tasks = list(project.tasks.select_related("assignee"))
    progress_percentage = project.progress_percentage()
    return {
        "project": project,
        "progress_percentage": progress_percentage,
        "progress_percentage_display": digits.en_to_fa(str(progress_percentage)),
        "task_count": len(tasks),
        "task_columns": [
            {
                "status": status,
                "label": label,
                "tasks": [task for task in tasks if task.status == status],
            }
            for status, label in Task.Status.choices
        ],
        "task_statuses": Task.Status.choices,
        "task_form": task_form if task_form is not None else TaskForm(project=project),
        "member_form": ProjectMemberForm(),
        "memberships": project.memberships.select_related("user"),
        "can_manage_members": is_project_admin(project, user),
    }


@login_required
def create_project(request):
    form = ProjectForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        project = create_project_with_owner(
            title=form.cleaned_data["title"],
            description=form.cleaned_data["description"],
            owner=request.user,
        )
        return redirect("projects:detail", pk=project.pk)

    return render(request, "projects/project_form.html", {"form": form})


@login_required
def project_detail(request, pk):
    project = _get_project(request.user, pk)
    return render(
        request,
        "projects/project_detail.html",
        _project_context(project, request.user),
    )


@login_required
@require_POST
def create_task(request, pk):
    project = _get_project(request.user, pk)
    form = TaskForm(request.POST, project=project)
    if form.is_valid():
        create_project_task(project=project, actor=request.user, **form.cleaned_data)
        return redirect("projects:detail", pk=project.pk)

    return render(
        request,
        "projects/project_detail.html",
        _project_context(project, request.user, task_form=form),
    )


@login_required
@require_safe
def gantt(request, pk):
    try:
        context = build_gantt_data(actor=request.user, project_id=pk)
    except Project.DoesNotExist:
        raise Http404 from None
    time_range = context["time_range"]
    day_count = time_range["day_count"]
    if day_count:
        # Limit the ruler to a year's worth of labels while keeping both endpoints.
        last_offset = day_count - 1
        step = max(1, ceil(last_offset / 365))
        context["gantt_ticks"] = [
            {"offset": offset, "date": time_range["start_date"] + timedelta(days=offset)}
            for offset in (*range(0, last_offset, step), last_offset)
        ]
    return render(request, "projects/gantt.html", context)


def _task_context(project, task, comment_form=None):
    return {
        "project": project,
        "task": task,
        "comments": task.comments.select_related("author").order_by("created_at", "pk"),
        "comment_form": comment_form if comment_form is not None else CommentForm(),
    }


@login_required
def task_detail(request, pk, task_pk):
    project = _get_project(request.user, pk)
    task = get_object_or_404(project.tasks.select_related("assignee"), pk=task_pk)
    return render(
        request,
        "projects/task_detail.html",
        _task_context(project, task),
    )


@login_required
@require_POST
def add_comment(request, pk, task_pk):
    project = _get_project(request.user, pk)
    task = get_object_or_404(project.tasks.select_related("assignee"), pk=task_pk)
    form = CommentForm(request.POST)
    if form.is_valid():
        create_task_comment(task=task, actor=request.user, body=form.cleaned_data["body"])
        messages.success(request, _("Comment added."))
        return redirect("projects:task_detail", pk=project.pk, task_pk=task.pk)
    return render(
        request,
        "projects/task_detail.html",
        _task_context(project, task, comment_form=form),
    )


@login_required
def edit_task(request, pk, task_pk):
    project = _get_project(request.user, pk)
    task = get_object_or_404(project.tasks.all(), pk=task_pk)
    form = TaskForm(
        request.POST if request.method == "POST" else None,
        instance=task,
        project=project,
    )
    if request.method == "POST" and form.is_valid():
        update_project_task(task=task, actor=request.user, **form.cleaned_data)
        messages.success(request, _("Task updated."))
        return redirect("projects:detail", pk=project.pk)
    return render(
        request,
        "projects/task_form.html",
        {"project": project, "task": task, "form": form},
    )


@login_required
@require_POST
def update_task_status(request, pk, task_pk):
    project = _get_project(request.user, pk)
    task = get_object_or_404(project.tasks.all(), pk=task_pk)
    try:
        change_task_status(
            task=task,
            actor=request.user,
            new_status=request.POST.get("status"),
        )
        messages.success(request, _("Task status updated."))
    except ValidationError as error:
        messages.error(request, error.messages[0])
    return redirect("projects:detail", pk=project.pk)


@login_required
@require_POST
def add_member(request, pk):
    project = _get_project(request.user, pk)
    form = ProjectMemberForm(request.POST)
    if form.is_valid():
        try:
            add_project_member(
                project=project,
                actor=request.user,
                username=form.cleaned_data["username"],
            )
            messages.success(request, "عضو به پروژه اضافه شد.")
        except (PermissionDenied, ValueError) as error:
            messages.error(request, str(error))
    else:
        messages.error(request, "نام کاربری معتبر وارد نشده است.")
    return redirect("projects:detail", pk=project.pk)


@login_required
@require_POST
def remove_member(request, pk, membership_pk):
    project = _get_project(request.user, pk)
    membership = get_object_or_404(
        ProjectMember,
        pk=membership_pk,
        project=project,
    )
    remove_project_member(project=project, actor=request.user, membership=membership)
    messages.success(request, "عضو از پروژه حذف شد.")
    return redirect("projects:detail", pk=project.pk)
