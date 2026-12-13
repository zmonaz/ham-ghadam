from datetime import date

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class Project(models.Model):
    title = models.CharField("عنوان پروژه", max_length=150)
    description = models.TextField("توضیحات", blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="owned_projects",
    )
    members = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="ProjectMember",
        through_fields=("project", "user"),
        related_name="projects",
        verbose_name="اعضا",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def progress_percentage(self):
        total = self.tasks.count()
        if total == 0:
            return 0
        completed = self.tasks.filter(status=Task.Status.DONE).count()
        return round(completed * 100 / total)


class ProjectMember(models.Model):
    class Role(models.TextChoices):
        ADMIN = "ADMIN", "مدیر پروژه"
        MEMBER = "MEMBER", "عضو تیم"

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="project_memberships",
    )
    role = models.CharField(
        "نقش",
        max_length=10,
        choices=Role.choices,
        default=Role.MEMBER,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("project", "user"),
                name="unique_project_member",
            )
        ]
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.user.username} - {self.project.title}"


class Task(models.Model):
    class Status(models.TextChoices):
        TODO = "TODO", "انجام‌نشده"
        IN_PROGRESS = "IN_PROGRESS", "در حال انجام"
        DONE = "DONE", "تکمیل‌شده"

    class Priority(models.TextChoices):
        LOW = "LOW", _("Low")
        MEDIUM = "MEDIUM", _("Medium")
        HIGH = "HIGH", _("High")

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField("عنوان تسک", max_length=200)
    description = models.TextField(_("Task description"), blank=True)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_tasks",
    )
    status = models.CharField(
        "وضعیت",
        max_length=15,
        choices=Status.choices,
        default=Status.TODO,
    )
    priority = models.CharField(
        _("Priority"), max_length=10, choices=Priority.choices, default=Priority.MEDIUM,
    )
    start_date = models.DateField(_("Start date"), null=True, blank=True)
    due_date = models.DateField(_("Due date"), null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(start_date__isnull=True)
                    | models.Q(due_date__isnull=True)
                    | models.Q(due_date__gte=models.F("start_date"))
                ),
                name="task_due_date_on_or_after_start",
                violation_error_message=_("Due date cannot be before the start date."),
            )
        ]

    def clean_fields(self, exclude=None):
        excluded = set(exclude or ())
        errors = {}
        if "description" not in excluded:
            if self.description is None:
                self.description = ""
            elif isinstance(self.description, str):
                self.description = self.description.strip()
            else:
                errors["description"] = [ValidationError(_("Enter a valid description."), code="invalid")]
        for name in ("start_date", "due_date"):
            if name in excluded:
                continue
            value = getattr(self, name)
            if value == "":
                setattr(self, name, None)
            elif value is not None and not isinstance(value, (date, str)):
                errors[name] = [ValidationError(_("Enter a valid date."), code="invalid")]
        try:
            super().clean_fields(exclude=excluded | errors.keys())
        except ValidationError as error:
            for name, field_errors in error.error_dict.items():
                if name in ("start_date", "due_date"):
                    field_errors = [ValidationError(_("Enter a valid date."), code="invalid")]
                errors[name] = field_errors
        if errors:
            raise ValidationError(errors)

    def clean(self):
        super().clean()
        if (
            isinstance(self.start_date, date)
            and isinstance(self.due_date, date)
            and self.due_date < self.start_date
        ):
            raise ValidationError({"due_date": _("Due date cannot be before the start date.")})

    def __str__(self):
        return self.title

    def is_overdue(self):
        return (
            self.due_date is not None
            and self.status != self.Status.DONE
            and self.due_date < timezone.localdate()
        )


class Comment(models.Model):
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    body = models.TextField(_("Comment"), error_messages={"blank": _("Enter a comment.")})
    created_at = models.DateTimeField(auto_now_add=True)

    def clean_fields(self, exclude=None):
        if "body" not in (exclude or ()) and isinstance(self.body, str):
            self.body = self.body.strip()
        super().clean_fields(exclude=exclude)
