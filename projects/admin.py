from django.contrib import admin
from django.db import models
from django.utils.translation import gettext_lazy as _

from .dates import JalaliDateField, JalaliDateInput, format_jalali_datetime
from .models import Project, ProjectMember, Task


class TaskInline(admin.TabularInline):
    model = Task
    extra = 0
    formfield_overrides = {
        models.DateField: {"form_class": JalaliDateField, "widget": JalaliDateInput},
    }


class ProjectMemberInline(admin.TabularInline):
    model = ProjectMember
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("title", "owner", "created_at_jalali")
    search_fields = ("title", "owner__username")
    inlines = (TaskInline, ProjectMemberInline)

    @admin.display(description=_("Created at"), ordering="created_at")
    def created_at_jalali(self, obj):
        return format_jalali_datetime(obj.created_at)


@admin.register(Task)
class TaskAdmin(admin.ModelAdmin):
    list_display = ("title", "project", "status", "assignee")
    list_filter = ("status",)
    formfield_overrides = {
        models.DateField: {"form_class": JalaliDateField, "widget": JalaliDateInput},
    }
