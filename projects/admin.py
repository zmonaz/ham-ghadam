from django.contrib import admin

from .models import Project, ProjectMember, Task


class TaskInline(admin.TabularInline):
    model = Task
    extra = 0
    # Keep date inputs hidden until Jalali input is available.
    exclude = ("start_date", "due_date")


class ProjectMemberInline(admin.TabularInline):
    model = ProjectMember
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("title", "owner", "created_at")
    search_fields = ("title", "owner__username")
    inlines = (TaskInline, ProjectMemberInline)


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("title", "project", "status", "assignee")
    list_filter = ("status",)
    exclude = ("start_date", "due_date")
