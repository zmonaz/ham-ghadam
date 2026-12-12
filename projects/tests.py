from datetime import date

from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.translation import gettext

from .models import Project, ProjectMember, Task
from .services import change_task_status, create_project_task, update_project_task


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

    def test_project_admin_can_add_member_and_member_can_view_project(self):
        project = Project.objects.create(title="Team project", owner=self.user)
        member = User.objects.create_user(username="member", password="test-pass-123")

        response = self.client.post(
            reverse("projects:add_member", args=[project.pk]),
            {"username": member.username},
        )

        self.assertRedirects(response, reverse("projects:detail", args=[project.pk]))
        self.assertTrue(project.memberships.filter(user=member).exists())

        self.client.force_login(member)
        response = self.client.get(reverse("projects:detail", args=[project.pk]))
        self.assertEqual(response.status_code, 200)

    def test_regular_member_cannot_add_member(self):
        project = Project.objects.create(title="Team project", owner=self.user)
        member = User.objects.create_user(username="member", password="test-pass-123")
        ProjectMember.objects.create(
            project=project,
            user=member,
            role=ProjectMember.Role.MEMBER,
        )
        outsider = User.objects.create_user(username="outsider", password="test-pass-123")
        self.client.force_login(member)

        response = self.client.post(
            reverse("projects:add_member", args=[project.pk]),
            {"username": outsider.username},
        )

        self.assertRedirects(response, reverse("projects:detail", args=[project.pk]))
        self.assertFalse(project.memberships.filter(user=outsider).exists())


class TaskBoardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="board-owner")
        cls.member = User.objects.create_user(username="board-member")
        cls.outsider = User.objects.create_user(username="board-outsider")
        cls.project = Project.objects.create(title="Team board", owner=cls.owner)
        cls.membership = ProjectMember.objects.create(project=cls.project, user=cls.member)
        cls.task = Task.objects.create(
            project=cls.project,
            title="Prepare report",
            assignee=cls.member,
        )

    def setUp(self):
        self.client.force_login(self.member)

    def task_url(self, name, task=None, project=None):
        return reverse(
            f"projects:{name}",
            args=[(project or self.project).pk, (task or self.task).pk],
        )

    def test_board_groups_tasks_by_status_and_renders_empty_columns(self):
        response = self.client.get(reverse("projects:detail", args=[self.project.pk]))

        self.assertEqual(response.status_code, 200)
        columns = response.context["task_columns"]
        self.assertEqual([column["status"] for column in columns], Task.Status.values)
        self.assertEqual([column["tasks"] for column in columns], [[self.task], [], []])
        self.assertContains(response, self.task.title)
        self.assertContains(response, f'id="task-{self.task.pk}"', count=1)
        self.assertContains(response, "kanban-empty", count=2)
        self.assertNotEqual(gettext("Assignee"), "Assignee")
        self.assertContains(response, gettext("Assignee"))

    def test_member_can_create_task_assigned_to_project_owner(self):
        response = self.client.post(
            reverse("projects:create_task", args=[self.project.pk]),
            {"title": "Review report", "status": Task.Status.IN_PROGRESS, "assignee": self.owner.pk},
        )

        self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
        task = self.project.tasks.get(title="Review report")
        self.assertEqual(task.assignee, self.owner)
        self.assertEqual(task.status, Task.Status.IN_PROGRESS)

    def test_create_rejects_assignee_from_another_project_and_keeps_board(self):
        other_project = Project.objects.create(title="Other team", owner=self.outsider)
        ProjectMember.objects.create(project=other_project, user=self.outsider)

        response = self.client.post(
            reverse("projects:create_task", args=[self.project.pk]),
            {"title": "Invalid assignment", "assignee": self.outsider.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("assignee", response.context["task_form"].errors)
        self.assertEqual(response.context["task_count"], 1)
        self.assertFalse(self.project.tasks.filter(title="Invalid assignment").exists())
        self.assertNotContains(response, self.outsider.username)

    def test_member_can_edit_and_unassign_task(self):
        response = self.client.get(self.task_url("edit_task"))
        self.assertEqual(response.context["form"].initial["assignee"], self.member.pk)
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            self.task_url("edit_task"),
            {"title": "Final report", "status": Task.Status.DONE, "assignee": ""},
        )

        self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Final report")
        self.assertEqual(self.task.status, Task.Status.DONE)
        self.assertIsNone(self.task.assignee)

    def test_invalid_edit_preserves_saved_task(self):
        for changes, error_field in [
            ({"title": ""}, "title"),
            ({"status": "ARCHIVED"}, "status"),
            ({"assignee": self.outsider.pk}, "assignee"),
        ]:
            with self.subTest(error_field=error_field):
                payload = {"title": "Changed report", "status": Task.Status.DONE, "assignee": ""}
                response = self.client.post(self.task_url("edit_task"), payload | changes)
                self.assertEqual(response.status_code, 200)
                self.assertIn(error_field, response.context["form"].errors)
                self.task.refresh_from_db()
                self.assertEqual(self.task.title, "Prepare report")
                self.assertEqual(self.task.status, Task.Status.TODO)
                self.assertEqual(self.task.assignee, self.member)

    def test_quick_status_changes_preserve_title_and_assignee(self):
        for status in [Task.Status.IN_PROGRESS, Task.Status.DONE, Task.Status.TODO]:
            with self.subTest(status=status):
                response = self.client.post(self.task_url("update_task_status"), {"status": status})
                self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
                self.task.refresh_from_db()
                self.assertEqual(self.task.status, status)
                self.assertEqual(self.task.title, "Prepare report")
                self.assertEqual(self.task.assignee, self.member)

    def test_quick_status_rejects_invalid_or_missing_status_and_get(self):
        for payload in [{"status": "ARCHIVED"}, {}]:
            with self.subTest(payload=payload):
                response = self.client.post(self.task_url("update_task_status"), payload)
                self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
                self.task.refresh_from_db()
                self.assertEqual(self.task.status, Task.Status.TODO)
        self.assertEqual(self.client.get(self.task_url("update_task_status")).status_code, 405)

    def test_task_changes_are_scoped_to_visible_project(self):
        own_project = Project.objects.create(title="Outsider project", owner=self.outsider)
        self.client.force_login(self.outsider)

        for project in [self.project, own_project]:
            for name in ["edit_task", "update_task_status"]:
                with self.subTest(project=project.pk, name=name):
                    response = self.client.post(
                        self.task_url(name, project=project),
                        {"title": "Unauthorized", "status": Task.Status.DONE},
                    )
                    self.assertEqual(response.status_code, 404)
        response = self.client.post(
            reverse("projects:create_task", args=[self.project.pk]), {"title": "Unauthorized"}
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get(self.task_url("edit_task")).status_code, 404)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, Task.Status.TODO)

    def test_services_enforce_membership_assignee_and_status_rules(self):
        for actor in [self.outsider, AnonymousUser()]:
            with self.subTest(actor=actor):
                with self.assertRaises(PermissionDenied):
                    change_task_status(task=self.task, actor=actor, new_status=Task.Status.DONE)
                with self.assertRaises(PermissionDenied):
                    create_project_task(project=self.project, actor=actor, title="Blocked")
        with self.assertRaises(ValidationError):
            create_project_task(
                project=self.project, actor=self.member, title="Blocked", assignee=self.outsider
            )
        with self.assertRaises(ValidationError):
            update_project_task(
                task=self.task, actor=self.member, title="Blocked",
                status=Task.Status.TODO, assignee=self.outsider,
            )
        with self.assertRaises(ValidationError):
            change_task_status(task=self.task, actor=self.member, new_status="ARCHIVED")
        self.task.refresh_from_db()
        self.assertEqual(self.task.assignee, self.member)
        self.assertEqual(self.task.title, "Prepare report")

    def test_removing_member_unassigns_only_this_projects_tasks(self):
        other_project = Project.objects.create(title="Other team", owner=self.member)
        other_task = Task.objects.create(project=other_project, title="Other report", assignee=self.member)
        self.client.force_login(self.owner)

        response = self.client.post(
            reverse("projects:remove_member", args=[self.project.pk, self.membership.pk])
        )

        self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
        self.task.refresh_from_db()
        other_task.refresh_from_db()
        self.assertIsNone(self.task.assignee)
        self.assertEqual(other_task.assignee, self.member)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(self.task_url("edit_task")).status_code, 404)

    def test_status_post_requires_csrf_and_authentication(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.member)
        response = client.post(self.task_url("update_task_status"), {"status": Task.Status.DONE})
        self.assertEqual(response.status_code, 403)
        self.client.logout()
        response = self.client.post(self.task_url("update_task_status"), {"status": Task.Status.DONE})
        self.assertRedirects(
            response,
            f'{reverse("accounts:login")}?next={self.task_url("update_task_status")}',
        )


class TaskDateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="date-owner")
        cls.member = User.objects.create_user(username="date-member")
        cls.outsider = User.objects.create_user(username="date-outsider")
        cls.project = Project.objects.create(title="Scheduled project", owner=cls.owner)
        ProjectMember.objects.create(project=cls.project, user=cls.member)
        cls.task = Task.objects.create(
            project=cls.project,
            title="Scheduled task",
            assignee=cls.member,
            start_date=date(2026, 12, 10),
            due_date=date(2026, 12, 15),
        )

    def test_service_creates_tasks_with_optional_standard_dates(self):
        for start_date, due_date in [
            (None, None),
            (date(2026, 12, 10), None),
            (None, date(2026, 12, 15)),
            (date(2026, 12, 10), date(2026, 12, 15)),
            (date(2026, 12, 10), date(2026, 12, 10)),
        ]:
            with self.subTest(start_date=start_date, due_date=due_date):
                task = create_project_task(
                    project=self.project,
                    actor=self.member,
                    title="New scheduled task",
                    start_date=start_date,
                    due_date=due_date,
                )
                task.refresh_from_db()
                self.assertEqual(task.start_date, start_date)
                self.assertEqual(task.due_date, due_date)

    def test_service_updates_preserve_omitted_dates_and_allow_explicit_clearing(self):
        for changes, expected_start, expected_due in [
            ({"start_date": date(2026, 12, 11)}, date(2026, 12, 11), date(2026, 12, 15)),
            ({"due_date": date(2026, 12, 16)}, date(2026, 12, 11), date(2026, 12, 16)),
            ({"start_date": None}, None, date(2026, 12, 16)),
            ({"due_date": None}, None, None),
            (
                {"start_date": date(2026, 12, 20), "due_date": date(2026, 12, 22)},
                date(2026, 12, 20),
                date(2026, 12, 22),
            ),
        ]:
            with self.subTest(changes=changes):
                update_project_task(
                    task=self.task,
                    actor=self.member,
                    title="Rescheduled task",
                    status=Task.Status.IN_PROGRESS,
                    assignee=self.owner,
                    **changes,
                )
                self.task.refresh_from_db()
                self.assertEqual(self.task.start_date, expected_start)
                self.assertEqual(self.task.due_date, expected_due)
                self.assertEqual(self.task.assignee, self.owner)

    def test_existing_edit_and_quick_status_change_keep_saved_dates(self):
        self.client.force_login(self.member)
        response = self.client.post(
            reverse("projects:edit_task", args=[self.project.pk, self.task.pk]),
            {"title": "Edited task", "status": Task.Status.IN_PROGRESS, "assignee": ""},
        )
        self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
        self.task.refresh_from_db()
        self.assertEqual(self.task.start_date, date(2026, 12, 10))
        self.assertEqual(self.task.due_date, date(2026, 12, 15))

        response = self.client.post(
            reverse("projects:update_task_status", args=[self.project.pk, self.task.pk]),
            {"status": Task.Status.DONE},
        )
        self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, Task.Status.DONE)
        self.assertEqual(self.task.start_date, date(2026, 12, 10))
        self.assertEqual(self.task.due_date, date(2026, 12, 15))

    def test_model_and_services_reject_reversed_dates_without_saving(self):
        invalid_task = Task(
            project=self.project,
            title="Invalid interval",
            start_date=date(2026, 12, 15),
            due_date=date(2026, 12, 10),
        )
        with self.assertRaises(ValidationError) as error:
            invalid_task.full_clean()
        self.assertEqual(
            error.exception.message_dict,
            {"due_date": [gettext("Due date cannot be before the start date.")]},
        )
        self.assertNotEqual(
            gettext("Due date cannot be before the start date."),
            "Due date cannot be before the start date.",
        )

        with self.assertRaises(ValidationError):
            create_project_task(
                project=self.project,
                actor=self.member,
                title="Invalid interval",
                start_date=invalid_task.start_date,
                due_date=invalid_task.due_date,
            )
        self.assertEqual(self.project.tasks.count(), 1)

        with self.assertRaises(ValidationError):
            update_project_task(
                task=self.task,
                actor=self.member,
                title="Invalid change",
                status=Task.Status.DONE,
                assignee=None,
                due_date=date(2026, 12, 9),
            )
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Scheduled task")
        self.assertEqual(self.task.status, Task.Status.TODO)
        self.assertEqual(self.task.assignee, self.member)
        self.assertEqual(self.task.start_date, date(2026, 12, 10))
        self.assertEqual(self.task.due_date, date(2026, 12, 15))

    def test_scheduled_services_still_enforce_membership_and_assignee(self):
        for actor, assignee, error_type in [
            (self.outsider, self.member, PermissionDenied),
            (AnonymousUser(), self.member, PermissionDenied),
            (self.member, self.outsider, ValidationError),
        ]:
            with self.subTest(actor=actor, assignee=assignee):
                with self.assertRaises(error_type):
                    create_project_task(
                        project=self.project,
                        actor=actor,
                        title="Blocked schedule",
                        assignee=assignee,
                        start_date=date(2026, 12, 20),
                        due_date=date(2026, 12, 22),
                    )
                with self.assertRaises(error_type):
                    update_project_task(
                        task=self.task,
                        actor=actor,
                        title="Blocked change",
                        status=Task.Status.DONE,
                        assignee=assignee,
                        start_date=date(2026, 12, 20),
                        due_date=date(2026, 12, 22),
                    )
                self.task.refresh_from_db()
                self.assertEqual(self.task.title, "Scheduled task")
                self.assertEqual(self.task.status, Task.Status.TODO)
                self.assertEqual(self.task.assignee, self.member)
                self.assertEqual(self.task.start_date, date(2026, 12, 10))
                self.assertEqual(self.task.due_date, date(2026, 12, 15))
        self.assertEqual(self.project.tasks.count(), 1)

    def test_database_rejects_reversed_dates_when_model_validation_is_bypassed(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Task.objects.filter(pk=self.task.pk).update(due_date=date(2026, 12, 9))
        self.task.refresh_from_db()
        self.assertEqual(self.task.due_date, date(2026, 12, 15))
