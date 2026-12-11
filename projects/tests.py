from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import Project, Task


class ProjectWorkflowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="test-pass-123")
        self.client.force_login(self.user)

    def test_user_can_create_project_and_add_task(self):
        response = self.client.post(
            reverse("projects:create"),
            {"title": "پروژه آزمایشی", "description": "شرح کوتاه"},
        )

        project = Project.objects.get(title="پروژه آزمایشی")
        self.assertEqual(project.owner, self.user)
        self.assertRedirects(response, reverse("projects:detail", args=[project.pk]))

        response = self.client.post(
            reverse("projects:create_task", args=[project.pk]),
            {"title": "ساخت صفحه اصلی"},
        )

        self.assertRedirects(response, reverse("projects:detail", args=[project.pk]))
        self.assertEqual(project.tasks.get().title, "ساخت صفحه اصلی")
        self.assertEqual(project.tasks.get().status, Task.Status.TODO)

    def test_project_is_private_to_its_owner(self):
        project = Project.objects.create(title="Private", owner=self.user)
        other_user = User.objects.create_user(username="other", password="test-pass-123")
        self.client.force_login(other_user)

        response = self.client.get(reverse("projects:detail", args=[project.pk]))

        self.assertEqual(response.status_code, 404)
