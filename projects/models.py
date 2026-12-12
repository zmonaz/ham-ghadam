from django.conf import settings
from django.db import models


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

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField("عنوان تسک", max_length=200)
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
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.title
