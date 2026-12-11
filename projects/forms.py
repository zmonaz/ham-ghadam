from django import forms

from .models import Project, Task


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
    class Meta:
        model = Task
        fields = ("title",)
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "عنوان کار"}),
        }
