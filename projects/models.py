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
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title


class Task(models.Model):
    class Status(models.TextChoices):
        TODO = "TODO", "انجام‌نشده"
        IN_PROGRESS = "IN_PROGRESS", "در حال انجام"
        DONE = "DONE", "تکمیل‌شده"

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name="tasks")
    title = models.CharField("عنوان تسک", max_length=200)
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
