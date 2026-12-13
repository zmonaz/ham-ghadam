from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from projects.models import Project, ProjectMember, Task


User = get_user_model()


class DashboardTaskTests(TestCase):
    def test_dashboard_requires_login_and_scopes_the_task_preview_to_each_user(self):
        url = reverse("dashboard:index")
        self.assertRedirects(self.client.get(url), f'{reverse("accounts:login")}?next={url}')
        owner = User.objects.create_user(username="list-owner")
        other = User.objects.create_user(username="list-other")
        project = Project.objects.create(title="Owner board", owner=owner)
        tasks = [project.tasks.create(title=f"Assignment {i:02}", assignee=owner) for i in range(11)]
        self.client.force_login(owner)
        response = self.client.get(url)
        self.assertEqual(response.context["project_count"], 1)
        self.assertEqual(response.context["open_task_count"], 11)
        self.assertEqual(response.context["assigned_task_count"], 11)
        self.assertEqual(list(response.context["assigned_tasks"]), tasks[:10])
        self.assertNotContains(response, tasks[-1].title)

        self.client.force_login(other)
        response = self.client.get(url)
        self.assertNotContains(response, project.title)
        self.assertNotContains(response, tasks[0].title)
        self.assertContains(response, reverse("projects:create"))
        self.assertEqual(list(response.context["projects"]), [])
        for key in ["project_count", "open_task_count", "assigned_task_count"]:
            self.assertEqual(response.context[key], 0)

    def test_dashboard_counts_shared_tasks_without_duplicates_or_private_data(self):
        user = User.objects.create_user(username="dashboard-user")
        teammate = User.objects.create_user(username="teammate")
        owned = Project.objects.create(title="Owned project", owner=user)
        shared = Project.objects.create(title="Shared project", owner=teammate)
        private = Project.objects.create(title="Private project", owner=teammate)
        ProjectMember.objects.create(project=owned, user=user, role=ProjectMember.Role.ADMIN)
        ProjectMember.objects.create(project=owned, user=teammate)
        membership = ProjectMember.objects.create(project=shared, user=user)
        Task.objects.create(project=owned, title="Owned task", assignee=user)
        Task.objects.create(project=owned, title="Completed task", status=Task.Status.DONE, assignee=user)
        assigned = Task.objects.create(project=shared, title="Shared assignment", assignee=user)
        Task.objects.create(project=shared, title="Unassigned shared task")
        Task.objects.create(project=private, title="Private assignment", assignee=user)
        self.client.force_login(user)

        response = self.client.get(reverse("dashboard:index"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["project_count"], 2)
        self.assertEqual(response.context["open_task_count"], 3)
        self.assertEqual(response.context["assigned_task_count"], 2)
        projects = {project.pk: project for project in response.context["projects"]}
        self.assertEqual(projects[owned.pk].task_count, 2)
        self.assertEqual(projects[owned.pk].open_task_count, 1)
        self.assertEqual(projects[shared.pk].task_count, 2)
        self.assertContains(response, assigned.title)
        self.assertNotContains(response, "Private assignment")
        self.assertNotContains(response, private.title)

        membership.delete()
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(response.context["assigned_task_count"], 1)
        self.assertNotContains(response, assigned.title)
