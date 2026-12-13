from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from .dates import MAX_JALALI_DATE, MIN_JALALI_DATE
from .models import Comment, Project, ProjectMember, Task


User = get_user_model()
_UNSET = object()


def visible_projects(user):
    if not user.is_authenticated:
        return Project.objects.none()
    return Project.objects.filter(
        Q(owner=user)
        | Q(pk__in=ProjectMember.objects.filter(user=user).values("project_id"))
    )


def build_gantt_data(*, actor, project_id):
    """Return a visible project's schedule in inclusive calendar days.

    Scheduled rows sort by start date, due date, then ID. Both offsets are
    zero-based from the earliest scheduled start. Incomplete and invalid rows
    stay in ID order and never contribute to the range.
    """
    project = visible_projects(actor).get(pk=project_id)
    tasks = project.tasks.only(
        "pk", "title", "status", "start_date", "due_date"
    ).order_by("pk")
    scheduled_tasks = []
    tasks_without_complete_range = []
    tasks_with_invalid_range = []

    for task in tasks:
        row = {
            "id": task.pk,
            "title": task.title,
            "status": task.status,
            "status_label": task.get_status_display(),
        }
        start_date = task.start_date
        due_date = task.due_date
        if start_date is None or due_date is None:
            tasks_without_complete_range.append(row)
            continue
        # DateField can hold dates outside the supported Jalali calendar.
        if not MIN_JALALI_DATE <= start_date <= due_date <= MAX_JALALI_DATE:
            tasks_with_invalid_range.append(row)
            continue

        scheduled_tasks.append({
            **row,
            "start_date": start_date,
            "due_date": due_date,
            "duration_days": (due_date - start_date).days + 1,
        })

    scheduled_tasks.sort(
        key=lambda task: (task["start_date"], task["due_date"], task["id"])
    )

    if scheduled_tasks:
        range_start = scheduled_tasks[0]["start_date"]
        range_end = max(task["due_date"] for task in scheduled_tasks)
        for task in scheduled_tasks:
            task["start_offset_days"] = (task["start_date"] - range_start).days
            task["end_offset_days"] = (task["due_date"] - range_start).days
        range_day_count = (range_end - range_start).days + 1
    else:
        range_start = None
        range_end = None
        range_day_count = 0

    return {
        "project": project,
        "scheduled_tasks": scheduled_tasks,
        "tasks_without_complete_range": tasks_without_complete_range,
        "tasks_with_invalid_range": tasks_with_invalid_range,
        "time_range": {
            "start_date": range_start,
            "end_date": range_end,
            "day_count": range_day_count,
        },
        "day_scale": {
            "unit": "day",
            "days_per_unit": 1,
            "duration_includes_end_date": True,
        },
    }


def create_project_with_owner(*, title, description, owner):
    with transaction.atomic():
        project = Project.objects.create(
            title=title,
            description=description,
            owner=owner,
        )
        ProjectMember.objects.create(
            project=project,
            user=owner,
            role=ProjectMember.Role.ADMIN,
        )
    return project


def is_project_member(project, user):
    if not user.is_authenticated:
        return False
    if project.owner_id == user.pk:
        return True
    return project.memberships.filter(user=user).exists()


def require_project_member(project, user):
    if not is_project_member(project, user):
        raise PermissionDenied("شما عضو این پروژه نیستید.")


def is_project_admin(project, user):
    if not user.is_authenticated:
        return False
    if project.owner_id == user.pk:
        return True
    return project.memberships.filter(user=user, role=ProjectMember.Role.ADMIN).exists()


def require_project_admin(project, user):
    if not is_project_admin(project, user):
        raise PermissionDenied(_("Only the project owner or an administrator can do this."))


def is_project_owner(project, user):
    return user.is_authenticated and project.owner_id == user.pk


def require_project_owner(project, user):
    if project is None or not is_project_owner(project, user):
        raise PermissionDenied(_("Only the project owner can delete this project."))


def update_project(*, project, actor, title, description=None):
    """Leave an omitted description untouched and clear it on an explicit empty string."""
    require_project_admin(project, actor)
    if not isinstance(title, str):
        raise ValidationError({"title": _("Enter a project title.")})
    if description is not None and not isinstance(description, str):
        raise ValidationError({"description": _("Enter a valid description.")})

    original = project.title, project.description
    project.title = title.strip()
    fields = ["title"]
    if description is not None:
        project.description = description.strip()
        fields.append("description")
    try:
        project.full_clean(exclude=["owner"])
    except ValidationError:
        project.title, project.description = original
        raise
    project.save(update_fields=fields)
    return project


@transaction.atomic
def delete_project(*, project, actor):
    # Check the current owner inside the transaction before cascading to related rows.
    current = visible_projects(actor).select_for_update().filter(pk=project.pk).first()
    require_project_owner(current, actor)
    current.delete()


def add_project_member(*, project, actor, username, role=ProjectMember.Role.MEMBER):
    require_project_admin(project, actor)
    try:
        user = User.objects.get(username=username)
    except User.DoesNotExist:
        raise ValueError("کاربری با این نام کاربری پیدا نشد.")
    if project.owner_id == user.pk:
        raise ValueError("مالک پروژه در حال حاضر مدیر این پروژه است.")
    membership, created = ProjectMember.objects.get_or_create(
        project=project,
        user=user,
        defaults={"role": role},
    )
    if not created:
        raise ValueError("این کاربر قبلاً به پروژه اضافه شده است.")
    return membership


def _save_project_task(task, actor):
    require_project_member(task.project, actor)
    if task.assignee_id and not is_project_member(task.project, task.assignee):
        raise ValidationError({"assignee": _("Select an assignee from this project.")})
    task.full_clean()
    task.save()
    return task


def create_project_task(
    *, project, actor, title, status=Task.Status.TODO, assignee=None,
    start_date=None, due_date=None, description="", priority=Task.Priority.MEDIUM,
):
    task = Task(
        project=project,
        title=title,
        description=description,
        status=status,
        priority=priority,
        assignee=assignee,
        start_date=start_date,
        due_date=due_date,
    )
    return _save_project_task(task, actor)


def update_project_task(
    *, task, actor, title, status, assignee,
    start_date=_UNSET, due_date=_UNSET, description=_UNSET, priority=_UNSET,
):
    original = {
        "title": task.title,
        "description": task.description,
        "status": task.status,
        "priority": task.priority,
        "assignee": task.assignee,
        "start_date": task.start_date,
        "due_date": task.due_date,
    }
    task.title = title
    task.status = status
    task.assignee = assignee
    if priority is not _UNSET:
        task.priority = priority
    if description is not _UNSET:
        task.description = description
    if start_date is not _UNSET:
        task.start_date = start_date
    if due_date is not _UNSET:
        task.due_date = due_date
    try:
        return _save_project_task(task, actor)
    except (ValidationError, PermissionDenied):
        # A rejected update must not leak changed values into a later save.
        for name, value in original.items():
            setattr(task, name, value)
        raise


def change_task_status(*, task, actor, new_status):
    require_project_member(task.project, actor)
    if new_status not in Task.Status.values:
        raise ValidationError(_("Select a valid task status."))
    task.status = new_status
    task.save(update_fields=["status"])
    return task


def create_task_comment(*, task, actor, body):
    require_project_member(task.project, actor)
    comment = Comment(task=task, author=actor, body=body)
    comment.full_clean()
    comment.save()
    return comment


@transaction.atomic
def remove_project_member(*, project, actor, membership):
    require_project_admin(project, actor)
    if membership.project_id != project.pk:
        raise ValidationError(_("This member does not belong to this project."))
    if membership.user_id == project.owner_id:
        raise PermissionDenied(_("The project owner cannot be removed."))
    project.tasks.filter(assignee_id=membership.user_id).update(assignee=None)
    membership.delete()
