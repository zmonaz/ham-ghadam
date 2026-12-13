import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from persiantools import digits

from .forms import CommentForm, ProjectForm, ProjectMemberForm, TaskForm
from .gantt import gantt_documents, gantt_print_context, gantt_ticks
from .gantt_pdf import render_gantt_pdf
from .models import Project, ProjectMember, Task
from .services import (
    add_project_member,
    build_gantt_data,
    change_task_status,
    create_project_task,
    create_project_with_owner,
    create_task_comment,
    delete_project,
    is_project_admin,
    is_project_owner,
    remove_project_member,
    require_project_admin,
    require_project_owner,
    update_project,
    update_project_task,
    visible_projects,
)


logger = logging.getLogger(__name__)


def _get_project(user, pk):
    return get_object_or_404(visible_projects(user), pk=pk)


def _project_context(project, user, task_form=None):
    tasks = list(project.tasks.select_related("assignee"))
    progress_percentage = project.progress_percentage()
    is_admin = is_project_admin(project, user)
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
        "can_manage_members": is_admin,
        "can_edit_project": is_admin,
        "can_delete_project": is_project_owner(project, user),
    }


@login_required
def create_project(request):
    form = ProjectForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        project = create_project_with_owner(
            title=form.cleaned_data["title"],
            description=form.cleaned_data["description"],
            owner=request.user,
        )
        return redirect("projects:detail", pk=project.pk)

    return render(request, "projects/project_form.html", {"form": form})


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def edit_project(request, pk):
    project = _get_project(request.user, pk)
    require_project_admin(project, request.user)
    data = request.POST if request.method == "POST" else None
    if data is not None:
        # A form opened for one project must not be submitted to another editable URL.
        if "project_id" in data and data.getlist("project_id") != [str(project.pk)]:
            raise Http404
        # An omitted textarea must not become an explicit clear on resubmission.
        if "description" not in data:
            data = data.copy()
            data["description"] = project.description

    form = ProjectForm(data, instance=project)
    if form.is_valid():
        try:
            update_project(
                project=project,
                actor=request.user,
                title=form.cleaned_data["title"],
                description=form.cleaned_data["description"] if "description" in request.POST else None,
            )
        except ValidationError as error:
            form.add_error(None, error)
        else:
            messages.success(request, _("Project updated."))
            return redirect("projects:detail", pk=project.pk)
    return render(request, "projects/project_form.html", {"form": form, "project": project})


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
@never_cache
def project_delete(request, pk):
    project = _get_project(request.user, pk)
    require_project_owner(project, request.user)
    if request.method == "POST":
        if request.POST.getlist("project_id") != [str(project.pk)]:
            raise Http404
        if request.POST.getlist("confirm") == ["delete"]:
            delete_project(project=project, actor=request.user)
            messages.success(request, _("Project deleted."))
            return redirect("dashboard:index")
        messages.error(request, _("Deletion was not confirmed. The project was kept."))
    return render(request, "projects/project_confirm_delete.html", {"project": project})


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


def _get_gantt_data(user, pk):
    try:
        return build_gantt_data(actor=user, project_id=pk)
    except Project.DoesNotExist:
        raise Http404 from None


@login_required
@require_safe
def gantt(request, pk):
    context = _get_gantt_data(request.user, pk)
    context["gantt_ticks"] = gantt_ticks(context["time_range"])
    context["single_document"] = gantt_documents(context["time_range"]).num_pages == 1
    return render(request, "projects/gantt.html", context)


def _gantt_print_context(request, pk):
    data = _get_gantt_data(request.user, pk)
    return gantt_print_context(data, request.GET.get("part", 1))


@login_required
@require_safe
@never_cache
def gantt_print(request, pk):
    return render(request, "projects/gantt_print.html", _gantt_print_context(request, pk))


@login_required
@require_safe
@never_cache
def gantt_pdf(request, pk):
    context = _gantt_print_context(request, pk)
    part = context["part"]
    try:
        pdf = render_gantt_pdf(context)
        if not pdf.startswith(b"%PDF-") or not pdf.rstrip().endswith(b"%%EOF"):
            raise ValueError("Incomplete Gantt PDF")
    except Exception:
        # Renderer diagnostics can include local paths and process details.
        logger.exception("Gantt PDF generation failed for project %s", pk)
        return render(
            request,
            "projects/gantt_pdf_error.html",
            {"project_pk": pk, "part": part},
            status=503,
        )

    # Membership can change while Chromium is printing a long schedule.
    if not visible_projects(request.user).filter(pk=pk).exists():
        raise Http404

    suffix = f"-part-{part.number}" if part.has_other_pages() else ""
    filename = f"gantt-{context['project'].pk}{suffix}.pdf"
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = content_disposition_header(True, filename)
    return response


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
