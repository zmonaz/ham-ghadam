from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from .dates import JalaliDateField
from .models import Comment, Project, Task

User = get_user_model()


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ("title", "description")
        labels = {
            "title": _("Project title"),
            "description": _("Description (optional)"),
        }
        error_messages = {
            "title": {
                "required": _("Enter a project title."),
                "max_length": _("Use at most %(limit_value)d characters for the project title."),
            },
        }
        widgets = {
            "title": forms.TextInput(attrs={
                "dir": "auto", "placeholder": _("For example: Website design"),
            }),
            "description": forms.Textarea(attrs={
                "dir": "auto", "rows": 3, "placeholder": _("Briefly describe the project goal"),
            }),
        }


class TaskForm(forms.ModelForm):
    start_date = JalaliDateField(label=_("Start date"), required=False)
    due_date = JalaliDateField(label=_("Due date"), required=False)

    def __init__(self, *args, project, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.project = project
        self.fields["status"].required = False
        self.fields["assignee"].queryset = User.objects.filter(
            Q(pk=project.owner_id)
            | Q(pk__in=project.memberships.values("user_id"))
        ).order_by("username")
        self.fields["assignee"].empty_label = _("Unassigned")

        # Older forms omit priority. On edits, only explicit blanks clear optional fields.
        if self.is_bound:
            names = ("priority",)
            if self.instance.pk:
                names += ("description", "status", "assignee", "start_date", "due_date")
            missing = [name for name in names if self.add_prefix(name) not in self.data]
            if missing:
                self.data = self.data.copy()
                for name in missing:
                    self.data[self.add_prefix(name)] = self[name].initial

    def clean_status(self):
        return self.cleaned_data["status"] or self.instance.status

    class Meta:
        model = Task
        fields = ("title", "description", "status", "priority", "assignee", "start_date", "due_date")
        labels = {
            "title": _("Task title"),
            "description": _("Description (optional)"),
            "status": _("Status"),
            "assignee": _("Assignee"),
        }
        widgets = {"description": forms.Textarea(attrs={"dir": "auto", "rows": 3})}
        error_messages = {
            "priority": {
                "required": _("Select a valid task priority."),
                "invalid_choice": _("Select a valid task priority."),
            },
        }


class CommentForm(forms.ModelForm):
    class Meta:
        model = Comment
        fields = ("body",)
        widgets = {"body": forms.Textarea(attrs={"rows": 4})}
        error_messages = {"body": {"required": _("Enter a comment.")}}


class ProjectMemberForm(forms.Form):
    username = forms.CharField(
        label="نام کاربری",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "مثلاً: Mona"}),
    )

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if not User.objects.filter(username=username).exists():
            raise forms.ValidationError("کاربری با این نام کاربری پیدا نشد.")
        return username
