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
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "مثلاً: طراحی وب‌سایت"}),
            "description": forms.Textarea(
                attrs={"rows": 3, "placeholder": "هدف پروژه را کوتاه توضیح دهید"}
            ),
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

    def clean_status(self):
        return self.cleaned_data["status"] or self.instance.status

    class Meta:
        model = Task
        fields = ("title", "status", "assignee", "start_date", "due_date")
        labels = {
            "title": _("Task title"),
            "status": _("Status"),
            "assignee": _("Assignee"),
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
