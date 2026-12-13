import re
from datetime import date, datetime, timedelta, timezone as datetime_timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pypdfium2 as pdfium
from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.utils.translation import gettext
from persiantools import digits

from .dates import JalaliDateField, format_jalali_date, format_jalali_datetime
from .models import Comment, Project, ProjectMember, Task
from .services import (
    build_gantt_data,
    change_task_status,
    create_project_task,
    create_project_with_owner,
    create_task_comment,
    delete_project,
    update_project,
    update_project_task,
)


class ProjectWorkflowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="owner", password="test-pass-123")
        self.client.force_login(self.user)

    def test_user_can_create_project_and_add_task(self):
        create_url = reverse("projects:create")
        form_page = self.client.get(create_url)
        self.assertContains(form_page, f'action="{create_url}"')
        self.assertContains(form_page, gettext("Create project"))
        self.assertNotContains(form_page, 'name="project_id"')
        response = self.client.post(
            create_url,
            {"title": "پروژه آزمایشی", "description": "شرح کوتاه"},
        )

        project = Project.objects.get(title="پروژه آزمایشی")
        self.assertEqual(project.owner, self.user)
        self.assertEqual(project.memberships.get(user=self.user).role, ProjectMember.Role.ADMIN)
        self.assertRedirects(response, reverse("projects:detail", args=[project.pk]))

        response = self.client.post(
            reverse("projects:create_task", args=[project.pk]),
            {"title": "ساخت صفحه اصلی"},
        )

        self.assertRedirects(response, reverse("projects:detail", args=[project.pk]))
        self.assertEqual(project.tasks.get().title, "ساخت صفحه اصلی")
        self.assertEqual(project.tasks.get().status, Task.Status.TODO)

    def test_guest_cannot_open_or_submit_the_create_form(self):
        self.client.logout()
        url = reverse("projects:create")
        for response in [self.client.get(url), self.client.post(url, {"title": "Guest project"})]:
            self.assertRedirects(response, f'{reverse("accounts:login")}?next={url}')
        self.assertFalse(Project.objects.exists())

    def test_create_requires_csrf_and_correcting_an_invalid_form_creates_one_owned_project(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        url = reverse("projects:create")
        page = client.get(url)
        other = User.objects.create_user(username="another-owner")
        fields = {"title": "New board", "description": "Draft details", "owner": other.pk, "members": [other.pk]}
        self.assertEqual(client.post(url, fields).status_code, 403)
        token = str(page.context["csrf_token"])
        self.assertEqual(client.put(url, HTTP_X_CSRFTOKEN=token).status_code, 405)
        fields["csrfmiddlewaretoken"] = token
        invalid = client.post(url, fields | {"title": " \t "})
        self.assertContains(invalid, gettext("Enter a project title."))
        self.assertContains(invalid, fields["description"])
        self.assertContains(invalid, f'action="{url}"')
        self.assertNotContains(invalid, 'name="project_id"')
        self.assertFalse(Project.objects.exists())
        self.assertFalse(ProjectMember.objects.exists())

        board = client.post(url, fields, follow=True)
        project = Project.objects.get()
        self.assertRedirects(board, reverse("projects:detail", args=[project.pk]))
        self.assertEqual(project.owner, self.user)
        membership = project.memberships.get()
        self.assertEqual((membership.user, membership.role), (self.user, ProjectMember.Role.ADMIN))
        self.assertContains(board, fields["description"])
        self.assertContains(board, reverse("projects:edit", args=[project.pk]))
        self.assertContains(board, reverse("projects:delete", args=[project.pk]))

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


class ProjectEditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="edit-owner")
        cls.admin = User.objects.create_user(username="edit-admin")
        cls.member = User.objects.create_user(username="edit-member")
        cls.outsider = User.objects.create_user(username="edit-outsider")
        cls.project = Project.objects.create(
            owner=cls.owner, title="OriginalProject", description="First line\nSecond line",
        )
        cls.admin_membership = cls.project.memberships.create(user=cls.admin, role=ProjectMember.Role.ADMIN)
        cls.project.memberships.create(user=cls.member)
        cls.board_url = reverse("projects:detail", args=[cls.project.pk])
        cls.edit_url = reverse("projects:edit", args=[cls.project.pk])

    def test_owner_and_admin_get_current_values_and_can_cancel_without_saving(self):
        original = Project.objects.values().get()
        for actor in [self.owner, self.admin]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                self.assertContains(self.client.get(self.board_url), f'href="{self.edit_url}"')
                response = self.client.get(self.edit_url, {"title": "Ignored", "description": ""})
                self.assertContains(response, gettext("Edit project"))
                self.assertContains(response, f'action="{self.edit_url}"')
                self.assertContains(response, f'name="project_id" value="{self.project.pk}"')
                self.assertContains(response, 'name="csrfmiddlewaretoken"')
                form = response.context["form"]
                self.assertFalse(form.is_bound)
                self.assertEqual(tuple(form.fields), ("title", "description"))
                for field in form:
                    self.assertContains(response, f'<label for="{field.id_for_label}">')
                    self.assertEqual(field.value(), original[field.name])
                self.assertContains(
                    response, f'<a class="button button-quiet" href="{self.board_url}">{gettext("Cancel")}</a>',
                    html=True,
                )
                self.assertContains(self.client.get(self.board_url), original["title"])
                self.assertEqual(Project.objects.values().get(), original)

    def test_admin_can_update_only_project_text_without_changing_related_data(self):
        self.client.force_login(self.admin)
        other = Project.objects.create(title="Another editable project", owner=self.admin)
        task = self.project.tasks.create(
            title="Review", assignee=self.member, status=Task.Status.IN_PROGRESS,
            start_date=date(2026, 3, 20), due_date=date(2026, 3, 21),
        )
        task.comments.create(author=self.member, body="Keep this discussion")
        self.project.tasks.create(title="Finished", status=Task.Status.DONE)
        related = [ProjectMember, Task, Comment]
        before = [list(model.objects.order_by("pk").values()) for model in related]
        projects = {row["id"]: row for row in Project.objects.values()}
        response = self.client.post(self.edit_url, {
            "title": "  Updated  ", "description": "  New details\nNext step  ",
            "project_id": self.project.pk, "id": other.pk, "pk": other.pk, "project": other.pk,
            "owner": self.outsider.pk, "owner_id": self.outsider.pk, "members": [self.outsider.pk],
            "role": ProjectMember.Role.MEMBER, "memberships": [], "created_at": "2000-01-01",
            "tasks": [], "status": Task.Status.DONE, "assignee": self.outsider.pk,
            "start_date": "", "due_date": "", "progress_percentage": 100,
        }, follow=True)
        self.assertRedirects(response, self.board_url)
        self.assertNotEqual(gettext("Project updated."), "Project updated.")
        self.assertContains(response, gettext("Project updated."))
        self.assertContains(response, "New details<br>Next step")
        self.assertEqual(response.context["progress_percentage"], 50)
        projects[self.project.pk].update(title="Updated", description="New details\nNext step")
        self.assertEqual({row["id"]: row for row in Project.objects.values()}, projects)
        self.assertEqual([list(model.objects.order_by("pk").values()) for model in related], before)

    def test_owner_can_rename_with_csrf_and_explicitly_clear_the_description(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        client.get(self.edit_url)
        fields = {"title": "Renamed", "project_id": self.project.pk}
        self.assertEqual(client.post(self.edit_url, fields).status_code, 403)
        self.assertEqual(client.post(self.edit_url, fields | {"csrfmiddlewaretoken": "bad"}).status_code, 403)
        self.assertEqual(Project.objects.get().title, self.project.title)
        fields["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        self.assertRedirects(client.post(self.edit_url, fields), self.board_url)
        renamed = Project.objects.get()
        self.assertEqual((renamed.title, renamed.description), ("Renamed", self.project.description))
        response = client.post(self.edit_url, fields | {"description": ""}, follow=True)
        self.assertRedirects(response, self.board_url)
        self.assertContains(response, gettext("No description has been added to this project."))
        self.project.refresh_from_db()
        self.assertEqual((self.project.title, self.project.description), ("Renamed", ""))

    def test_invalid_title_preserves_saved_data_and_allows_correction(self):
        self.client.force_login(self.admin)
        original = Project.objects.values().get()
        draft = "Revised <details>\nKeep this line"
        for title in [None, "", " \t\u2003\u00a0 ", "W" * 151]:
            with self.subTest(title=title):
                fields = {"title": title, "description": draft} if title is not None else {}
                response = self.client.post(self.edit_url, fields)
                self.assertEqual(response.status_code, 200)
                form = response.context["form"]
                self.assertTrue(form.has_error("title", "max_length" if title and title.strip() else "required"))
                self.assertContains(response, form.errors["title"][0])
                self.assertContains(response, 'aria-invalid="true"')
                self.assertContains(response, 'aria-describedby="id_title_error"')
                self.assertContains(response, 'id="id_title_error"', count=1)
                self.assertNotContains(response, gettext("Project updated."))
                if fields:
                    self.assertContains(response, escape(draft))
                    self.assertEqual(form["title"].value(), title)
                else:
                    self.assertEqual(form["description"].value(), original["description"])
                self.assertEqual(Project.objects.values().get(), original)
        response = self.client.post(self.edit_url, {"title": "Corrected", "description": draft})
        self.assertRedirects(response, self.board_url)
        self.assertEqual(Project.objects.get().description, draft)

    def test_member_cannot_edit_even_with_admin_rights_on_another_project(self):
        other = Project.objects.create(title="My own project", owner=self.member)
        self.client.force_login(self.member)
        self.assertNotContains(self.client.get(self.board_url), f'href="{self.edit_url}"')
        self.assertEqual(self.client.get(self.edit_url).status_code, 403)
        for fields in [
            {}, {"title": "Blocked"},
            {"title": "Blocked", "role": ProjectMember.Role.ADMIN, "project_id": other.pk},
        ]:
            self.assertEqual(self.client.post(self.edit_url, fields).status_code, 403)
        self.assertEqual(Project.objects.get(pk=self.project.pk).title, self.project.title)

    def test_service_rejection_redisplays_the_edit_form_without_a_second_save(self):
        self.client.force_login(self.admin)
        original = Project.objects.values().get()
        draft = {"title": "Proposed title", "description": "Proposed details"}
        error = ValidationError({"title": "Please choose a different title."})
        with patch("projects.views.update_project", side_effect=error):
            response = self.client.post(self.edit_url, draft)
        self.assertContains(response, error.message_dict["title"][0])
        self.assertContains(response, f'action="{self.edit_url}"')
        self.assertContains(response, original["title"])
        self.assertContains(response, draft["title"])
        self.assertContains(response, draft["description"])
        self.assertNotContains(response, gettext("Project updated."))
        self.assertEqual(Project.objects.values().get(), original)

    def test_guest_outsider_and_removed_admin_cannot_read_or_submit_the_form(self):
        fields = {"title": "Blocked", "description": ""}
        for response in [self.client.get(self.edit_url), self.client.post(self.edit_url, fields)]:
            self.assertRedirects(response, f'{reverse("accounts:login")}?next={self.edit_url}')
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.edit_url).status_code, 200)
        self.admin_membership.delete()
        self.project.tasks.create(title="Old assignment", assignee=self.outsider)
        for actor in [self.admin, self.outsider]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                for response in [self.client.get(self.edit_url), self.client.post(self.edit_url, fields)]:
                    self.assertNotContains(response, self.project.title, status_code=404)
                    self.assertNotContains(response, 'name="description"', status_code=404)
        saved = Project.objects.get()
        self.assertEqual((saved.title, saved.description), (self.project.title, self.project.description))

    def test_mismatched_form_and_url_ids_cannot_move_an_edit_between_projects(self):
        self.client.force_login(self.owner)
        other = Project.objects.create(title="Also editable", owner=self.owner)
        private = Project.objects.create(title="Private", owner=self.outsider)
        before = list(Project.objects.order_by("pk").values())
        for target, posted in [
            (self.project.pk, other.pk), (other.pk, self.project.pk),
            (self.project.pk, [other.pk, self.project.pk]),
            (private.pk, self.project.pk), (private.pk + 1, self.project.pk),
        ]:
            with self.subTest(target=target, posted=posted):
                response = self.client.post(reverse("projects:edit", args=[target]), {
                    "project_id": posted, "title": "Wrong project", "description": "Wrong details",
                })
                self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.put(self.edit_url, "title=Blocked").status_code, 405)
        self.assertEqual(list(Project.objects.order_by("pk").values()), before)

    def test_service_checks_current_admin_role_and_validates_before_saving(self):
        original = Project.objects.values().get()
        self.admin_membership.delete()
        for actor in [self.member, self.admin, self.outsider, AnonymousUser()]:
            with self.subTest(actor=actor), self.assertRaises(PermissionDenied):
                update_project(project=self.project, actor=actor, title="Blocked", description="")
        with self.assertRaises(ValidationError) as error:
            update_project(project=self.project, actor=self.owner, title="Rejected", description=[])
        self.assertIn("description", error.exception.message_dict)
        for title in [None, 123, "", " \n\u2003", "W" * 151]:
            with self.subTest(title=title):
                with self.assertRaises(ValidationError) as error:
                    update_project(project=self.project, actor=self.owner, title=title, description="Rejected")
                self.assertIn("title", error.exception.message_dict)
                self.assertEqual(self.project.title, original["title"])
                self.assertEqual(self.project.description, original["description"])
        self.assertEqual(Project.objects.values().get(), original)
        update_project(project=self.project, actor=self.owner, title="  Revised  ")
        saved = Project.objects.get()
        self.assertEqual((saved.title, saved.description), ("Revised", original["description"]))

    def test_long_mixed_text_is_escaped_and_the_new_title_reaches_every_project_view(self):
        task = self.project.tasks.create(title="Assigned", assignee=self.member)
        title = (gettext("Project title") + ' <em>Release & "API"</em> ').ljust(150, "W")
        description = gettext("Project tasks") + "\n</textarea><b>Details</b>\n" + "D" * 500
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.post(self.edit_url, {
            "title": title, "description": description,
        }), self.board_url)
        form = self.client.get(self.edit_url)
        self.assertContains(form, f'value="{escape(title)}"')
        self.assertContains(form, escape(description))
        self.client.force_login(self.member)
        for url in [
            self.board_url, reverse("dashboard:index"),
            reverse("projects:task_detail", args=[self.project.pk, task.pk]),
            reverse("projects:edit_task", args=[self.project.pk, task.pk]),
            reverse("projects:gantt", args=[self.project.pk]),
            reverse("projects:gantt_print", args=[self.project.pk]),
        ]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, escape(title))
                self.assertNotContains(response, self.project.title)
                self.assertNotContains(response, "<em>Release")
                self.assertNotContains(response, "<b>Details</b>")
                if url in [self.board_url, reverse("dashboard:index")]:
                    self.assertContains(response, "<br>&lt;/textarea&gt;&lt;b&gt;Details&lt;/b&gt;<br>")
        self.assertContains(self.client.get(self.board_url), "D" * 500)


class ProjectDeleteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="delete-owner")
        cls.admin = User.objects.create_user(username="delete-admin")
        cls.member = User.objects.create_user(username="delete-member")
        cls.outsider = User.objects.create_user(username="delete-outsider")
        cls.project = create_project_with_owner(
            owner=cls.owner, title="Archive project", description="Private project details",
        )
        cls.admin_membership = cls.project.memberships.create(user=cls.admin, role=ProjectMember.Role.ADMIN)
        cls.project.memberships.create(user=cls.member)
        cls.task = cls.project.tasks.create(
            title="Project task", assignee=cls.member,
            start_date=date(2026, 3, 20), due_date=date(2026, 3, 21),
        )
        cls.task.comments.create(author=cls.admin, body="Project discussion")
        cls.board_url = reverse("projects:detail", args=[cls.project.pk])
        cls.url = reverse("projects:delete", args=[cls.project.pk])
        cls.confirmation = {"project_id": cls.project.pk, "confirm": "delete"}

    def project_data(self):
        return {
            model: list(model.objects.order_by("pk").values())
            for model in [Project, ProjectMember, Task, Comment]
        }

    def test_owner_can_review_the_effects_and_cancel_without_changes(self):
        self.client.force_login(self.owner)
        title = (gettext("Project title") + ' <em>API & "Demo"</em> ').ljust(150, "W")
        Project.objects.filter(pk=self.project.pk).update(title=title)
        before = self.project_data()
        self.assertContains(self.client.get(self.board_url), f'href="{self.url}"')
        page = self.client.get(self.url, self.confirmation)
        self.assertIn("no-store", page["Cache-Control"])
        self.assertContains(page, f'<bdi>{escape(title)}</bdi>', html=True)
        self.assertNotContains(page, title)
        for label in [
            "Delete project?", "This action cannot be undone.", "Permanently delete project",
            "All tasks, comments and memberships in this project will be deleted. "
            "Team members will keep their accounts and other projects.",
        ]:
            self.assertNotEqual(gettext(label), label)
            self.assertContains(page, gettext(label))
        self.assertContains(page, f'method="post" action="{self.url}"')
        self.assertContains(page, f'name="project_id" value="{self.project.pk}"')
        self.assertContains(page, 'name="confirm" value="delete"')
        self.assertContains(
            page, f'<a class="button button-outline" href="{self.board_url}">{gettext("Cancel")}</a>',
            html=True,
        )
        self.assertEqual(self.client.head(self.url).status_code, 200)
        self.assertEqual(self.client.delete(self.url).status_code, 405)
        self.assertContains(self.client.get(self.board_url), self.task.title)
        self.assertEqual(self.project_data(), before)

    def test_confirmed_post_requires_csrf_and_removes_only_this_projects_data(self):
        other = create_project_with_owner(owner=self.owner, title="Keep this project", description="")
        other.memberships.create(user=self.member)
        other_task = other.tasks.create(title="Keep this task", assignee=self.member, due_date=self.task.due_date)
        other_task.comments.create(author=self.member, body="Keep this comment")
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        page = client.get(self.url)
        self.assertContains(page, 'name="csrfmiddlewaretoken"')
        before = self.project_data()
        users = set(User.objects.values_list("pk", flat=True))
        for extra in [{}, {"csrfmiddlewaretoken": "invalid"}]:
            self.assertEqual(client.post(self.url, self.confirmation | extra).status_code, 403)
        self.assertEqual(self.project_data(), before)

        fields = self.confirmation | {
            "csrfmiddlewaretoken": str(page.context["csrf_token"]),
            "pk": other.pk, "project": other.pk, "task_id": other_task.pk, "owner": self.member.pk,
        }
        response = client.post(self.url, fields, follow=True)
        self.assertRedirects(response, reverse("dashboard:index"))
        self.assertNotEqual(gettext("Project deleted."), "Project deleted.")
        self.assertContains(response, gettext("Project deleted."))
        self.assertNotContains(response, self.project.title)
        self.assertContains(response, other.title)
        self.assertEqual(response.context["project_count"], 1)
        self.assertEqual(client.post(self.url, fields).status_code, 404)
        self.assertEqual(set(User.objects.values_list("pk", flat=True)), users)
        for model, key, value in [
            (Project, "id", other.pk), (ProjectMember, "project_id", other.pk),
            (Task, "project_id", other.pk), (Comment, "task_id", other_task.pk),
        ]:
            expected = [row for row in before[model] if row[key] == value]
            self.assertEqual(list(model.objects.order_by("pk").values()), expected)
        client.force_login(self.member)
        dashboard = client.get(reverse("dashboard:index"))
        self.assertContains(dashboard, other_task.title)
        self.assertNotContains(dashboard, self.task.title)
        for url in [self.board_url, reverse("projects:gantt", args=[self.project.pk]),
                    reverse("projects:task_detail", args=[self.project.pk, self.task.pk])]:
            self.assertEqual(client.get(url).status_code, 404)

    def test_incomplete_or_mismatched_confirmation_cannot_delete_either_owned_project(self):
        self.client.force_login(self.owner)
        other = Project.objects.create(title="Also mine", owner=self.owner)
        before = self.project_data()
        for extra in [{}, {"confirm": "cancel"}, {"confirm": ["cancel", "delete"]}]:
            response = self.client.post(self.url, {"project_id": self.project.pk} | extra)
            self.assertContains(response, gettext("Deletion was not confirmed. The project was kept."))
        for posted in [None, other.pk, [other.pk, self.project.pk]]:
            data = {"confirm": "delete"}
            if posted is not None:
                data["project_id"] = posted
            self.assertEqual(self.client.post(self.url, data).status_code, 404)
        other_url = reverse("projects:delete", args=[other.pk])
        self.assertEqual(self.client.post(other_url, self.confirmation).status_code, 404)
        self.assertEqual(self.project_data(), before)

    def test_admin_and_member_cannot_open_or_confirm_deletion(self):
        before = self.project_data()
        for actor in [self.admin, self.member]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                board = self.client.get(self.board_url)
                self.assertNotContains(board, f'href="{self.url}"')
                if actor == self.admin:
                    self.assertContains(board, reverse("projects:edit", args=[self.project.pk]))
                self.assertEqual(self.client.get(self.url).status_code, 403)
                forged = self.confirmation | {"owner_id": actor.pk, "actor": self.owner.pk}
                self.assertEqual(self.client.post(self.url, forged).status_code, 403)
        self.assertEqual(self.project_data(), before)

    def test_guest_nonmember_and_removed_admin_cannot_access_deletion(self):
        self.admin_membership.delete()
        before = self.project_data()
        for response in [self.client.get(self.url), self.client.post(self.url, self.confirmation)]:
            self.assertRedirects(response, f'{reverse("accounts:login")}?next={self.url}')
        for actor in [self.admin, self.outsider]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                for response in [self.client.get(self.url), self.client.post(self.url, self.confirmation)]:
                    self.assertNotContains(response, self.project.title, status_code=404)
        self.assertEqual(self.project_data(), before)

    def test_service_requires_the_current_owner_even_with_a_stale_instance(self):
        before = self.project_data()
        for actor in [self.admin, self.member, self.outsider, AnonymousUser()]:
            with self.subTest(actor=actor), self.assertRaises(PermissionDenied):
                delete_project(project=self.project, actor=actor)
        self.assertEqual(self.project_data(), before)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        Project.objects.filter(pk=self.project.pk).update(owner=self.admin)
        with self.assertRaises(PermissionDenied):
            delete_project(project=self.project, actor=self.owner)
        self.assertEqual(self.client.post(self.url, self.confirmation).status_code, 403)
        self.assertTrue(self.task.comments.exists())

    def test_owner_without_a_membership_can_delete_an_empty_project(self):
        empty = Project.objects.create(title="Empty project", owner=self.owner)
        self.client.force_login(self.owner)
        response = self.client.post(reverse("projects:delete", args=[empty.pk]), {
            "project_id": empty.pk, "confirm": "delete",
        })
        self.assertRedirects(response, reverse("dashboard:index"))
        self.assertEqual(Project.objects.get(), self.project)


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
        self.assertEqual(task.description, "")

    def test_multiline_description_survives_creation_editing_and_quick_status_changes(self):
        board_url = reverse("projects:detail", args=[self.project.pk])
        board = self.client.get(board_url)
        self.assertContains(board, '<label for="id_description">')
        self.assertContains(board, gettext("Description (optional)"))
        self.assertFalse(board.context["task_form"].fields["description"].required)
        description = gettext("Task title") + " / API\n\nReview <draft> & notes"
        fields = {
            "title": "Release notes", "description": description, "assignee": self.member.pk,
            "status": Task.Status.IN_PROGRESS, "start_date": "1405/01/01", "due_date": "1405/01/02",
        }
        response = self.client.post(reverse("projects:create_task", args=[self.project.pk]), fields)
        self.assertRedirects(response, board_url)
        task = self.project.tasks.get(title=fields["title"])
        self.assertEqual(task.description, description)
        comment = task.comments.create(author=self.member, body="Keep this discussion")
        original = Task.objects.values().get(pk=task.pk)
        edit_url = self.task_url("edit_task", task)
        self.client.force_login(self.owner)
        form_page = self.client.get(edit_url)
        self.assertEqual(form_page.context["form"]["description"].value(), description)
        self.assertContains(form_page, escape(description))
        revised = "Updated notes\nNext steps"
        self.assertRedirects(self.client.post(edit_url, fields | {"description": revised}), board_url)
        self.assertEqual(Task.objects.values().get(pk=task.pk), original | {"description": revised})
        self.assertEqual(task.comments.get(), comment)
        self.assertContains(self.client.get(self.task_url("task_detail", task)), "Updated notes<br>Next steps")
        self.client.post(self.task_url("update_task_status", task), {"status": Task.Status.DONE})
        task.refresh_from_db()
        self.assertEqual((task.status, task.description), (Task.Status.DONE, revised))

    def test_omitted_description_is_preserved_but_an_empty_field_clears_it(self):
        self.task.description = "Already saved"
        self.task.save(update_fields=["description"])
        url = self.task_url("edit_task")
        fields = {"title": "Revised title", "assignee": self.member.pk}
        invalid = self.client.post(url, fields | {"title": ""})
        self.assertContains(invalid, self.task.description)
        self.client.post(url, fields)
        self.task.refresh_from_db()
        self.assertEqual((self.task.title, self.task.description), (fields["title"], "Already saved"))
        self.client.post(url, fields | {"description": ""})
        self.task.refresh_from_db()
        self.assertEqual(self.task.description, "")
        message = "No description has been added to this task."
        self.assertNotEqual(gettext(message), message)
        self.assertContains(self.client.get(self.task_url("task_detail")), gettext(message))

    def test_invalid_create_and_edit_keep_the_description_draft_without_saving(self):
        draft = "New draft\n</textarea><b>Notes</b>"
        self.task.description = "Saved details"
        self.task.save(update_fields=["description"])
        fields = {
            "title": "Revision", "description": draft,
            "start_date": "1405/01/02", "due_date": "1405/01/01",
        }
        for url, form_name in [
            (reverse("projects:create_task", args=[self.project.pk]), "task_form"),
            (self.task_url("edit_task"), "form"),
        ]:
            with self.subTest(url=url):
                response = self.client.post(url, fields)
                self.assertContains(response, escape(draft))
                self.assertNotContains(response, "</textarea><b>Notes</b>")
                self.assertIn("due_date", response.context[form_name].errors)
                self.assertEqual(self.project.tasks.get().description, "Saved details")

    def test_service_preserves_omitted_descriptions_and_restores_rejected_updates(self):
        task = create_project_task(
            project=self.project, actor=self.member, title="Plan", description="  Part one\nPart two  ",
        )
        fields = {"task": task, "title": "Revised plan", "status": task.status, "assignee": self.member}
        update_project_task(actor=self.owner, **fields)
        task.refresh_from_db()
        self.assertEqual(task.description, "Part one\nPart two")
        for actor, changes, exception in [
            (self.outsider, {"description": "Blocked"}, PermissionDenied),
            (self.member, {"description": ["Invalid"]}, ValidationError),
            (self.member, {"description": "Rejected", "assignee": self.outsider}, ValidationError),
        ]:
            with self.subTest(actor=actor, changes=changes):
                with self.assertRaises(exception):
                    update_project_task(actor=actor, **(fields | changes))
                self.assertEqual(task.description, "Part one\nPart two")
                self.assertEqual(Task.objects.get(pk=task.pk).description, task.description)
        update_project_task(actor=self.member, description=" \t\n\u2003 ", **fields)
        task.refresh_from_db()
        self.assertEqual(task.description, "")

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


class TaskPriorityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="priority-owner")
        cls.member = User.objects.create_user(username="priority-member")
        cls.project = Project.objects.create(title="Priorities", owner=cls.owner)
        cls.membership = cls.project.memberships.create(user=cls.member)
        cls.task = cls.project.tasks.create(
            title="Design", description="Keep these notes", assignee=cls.member,
            status=Task.Status.IN_PROGRESS, priority=Task.Priority.HIGH,
            start_date=date(2026, 3, 21), due_date=date(2026, 3, 22),
        )
        cls.board_url = reverse("projects:detail", args=[cls.project.pk])
        cls.create_url = reverse("projects:create_task", args=[cls.project.pk])
        cls.edit_url = reverse("projects:edit_task", args=[cls.project.pk, cls.task.pk])

    def setUp(self):
        self.client.force_login(self.member)

    def test_medium_default_and_omitted_priority_in_older_forms(self):
        board = self.client.get(self.board_url)
        self.assertContains(board, '<label for="id_priority">')
        self.assertContains(board, f'<option value="MEDIUM" selected>{gettext("Medium")}</option>', html=True)
        self.assertRedirects(self.client.post(self.create_url, {"title": "Legacy form"}), self.board_url)
        created = self.project.tasks.get(title="Legacy form")
        self.assertEqual(created.priority, Task.Priority.MEDIUM)
        self.assertRedirects(self.client.post(self.edit_url, {"title": "Revised design"}), self.board_url)
        self.task.refresh_from_db()
        self.assertEqual(self.task.priority, Task.Priority.HIGH)
        self.assertEqual(self.task.title, "Revised design")

    def test_all_priorities_are_translated_on_cards_and_details_without_reordering(self):
        self.assertNotEqual(gettext("Priority"), "Priority")
        created = []
        for value, label in [("LOW", "Low"), ("HIGH", "High"), ("MEDIUM", "Medium")]:
            with self.subTest(priority=value):
                self.assertNotEqual(gettext(label), label)
                fields = {"title": f"Review {value}", "priority": value}
                board = self.client.post(self.create_url, fields, follow=True)
                self.assertRedirects(board, self.board_url)
                task = self.project.tasks.get(title=fields["title"])
                created.append(task)
                self.assertEqual(task.priority, value)
                card = board.content.decode().split(f'id="task-{task.pk}"', 1)[1].split("</article>", 1)[0]
                self.assertIn(f'{gettext("Priority")}: {gettext(label)}', card)
                detail = self.client.get(reverse("projects:task_detail", args=[self.project.pk, task.pk]))
                self.assertContains(detail, f'<dt>{gettext("Priority")}</dt><dd>{gettext(label)}</dd>', html=True)
        self.assertEqual(board.context["task_columns"][0]["tasks"], created)

    def test_editing_priority_preserves_the_rest_of_the_task_and_quick_status_keeps_priority(self):
        comment = self.task.comments.create(author=self.member, body="Keep this discussion")
        original = self.project.tasks.values().get()
        self.client.force_login(self.owner)
        page = self.client.get(self.edit_url)
        self.assertContains(page, f'<option value="HIGH" selected>{gettext("High")}</option>', html=True)
        for priority in [Task.Priority.LOW, Task.Priority.MEDIUM, Task.Priority.HIGH]:
            with self.subTest(priority=priority):
                response = self.client.post(self.edit_url, {"title": self.task.title, "priority": priority})
                self.assertRedirects(response, self.board_url)
                self.assertEqual(self.project.tasks.values().get(), original | {"priority": priority})
                self.assertEqual(self.task.comments.get(), comment)
        response = self.client.post(
            reverse("projects:update_task_status", args=[self.project.pk, self.task.pk]),
            {"status": Task.Status.DONE, "priority": Task.Priority.LOW},
        )
        self.assertRedirects(response, self.board_url)
        self.assertEqual(self.project.tasks.values().get(), original | {"status": Task.Status.DONE})

    def test_invalid_priority_keeps_form_draft_and_saved_values(self):
        original = self.project.tasks.values().get()
        error = gettext("Select a valid task priority.")
        self.assertNotEqual(error, "Select a valid task priority.")
        for url, key in [(self.create_url, "task_form"), (self.edit_url, "form")]:
            for value in ["URGENT", "", "high"]:
                with self.subTest(url=url, priority=value):
                    response = self.client.post(url, {
                        "title": "Priority draft", "priority": value, "status": Task.Status.DONE,
                        "assignee": "", "description": "Draft notes", "due_date": "1405/01/03",
                    })
                    self.assertEqual(response.context[key].errors, {"priority": [error]})
                    self.assertContains(response, error)
                    self.assertContains(response, 'aria-describedby="id_priority_error"')
                    self.assertContains(response, 'id="id_priority_error"', count=1)
                    self.assertContains(response, "Draft notes")
                    self.assertEqual(self.project.tasks.values().get(), original)

    def test_service_validates_priority_and_restores_the_task_after_rejection(self):
        created = create_project_task(project=self.project, actor=self.owner, title="Default priority")
        self.assertEqual(created.priority, Task.Priority.MEDIUM)
        fields = {"task": self.task, "actor": self.member, "title": "Review", "status": Task.Status.TODO,
                  "assignee": self.owner}
        original = Task.objects.values().get(pk=self.task.pk)
        for value in ["URGENT", "", None]:
            with self.subTest(priority=value):
                with self.assertRaises(ValidationError) as error:
                    create_project_task(project=self.project, actor=self.owner, title="Rejected", priority=value)
                self.assertIn("priority", error.exception.message_dict)
                with self.assertRaises(ValidationError) as error:
                    update_project_task(**fields, priority=value)
                self.assertIn("priority", error.exception.message_dict)
                self.assertEqual(self.task.priority, Task.Priority.HIGH)
                self.assertEqual(Task.objects.values().get(pk=self.task.pk), original)
        self.assertEqual(self.project.tasks.count(), 2)
        update_project_task(**fields)
        self.task.refresh_from_db()
        self.assertEqual(self.task.priority, Task.Priority.HIGH)
        self.membership.delete()
        with self.assertRaises(PermissionDenied):
            update_project_task(**fields, priority=Task.Priority.LOW)
        self.assertEqual(self.task.priority, Task.Priority.HIGH)
        self.assertEqual(self.client.post(self.edit_url, {"title": "Blocked", "priority": "LOW"}).status_code, 404)
        self.task.refresh_from_db()
        self.assertEqual(self.task.priority, Task.Priority.HIGH)


class ProjectProgressTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="progress-owner")
        cls.member = User.objects.create_user(username="progress-member")
        cls.outsider = User.objects.create_user(username="progress-outsider")
        cls.project = Project.objects.create(title="Progress project", owner=cls.owner)
        cls.membership = ProjectMember.objects.create(project=cls.project, user=cls.member)

    def setUp(self):
        self.client.force_login(self.member)
        self.board_url = reverse("projects:detail", args=[self.project.pk])

    def assert_progress(self, response, expected):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["progress_percentage"], expected)
        self.assertContains(
            response,
            f'<progress id="project-progress" value="{expected}" max="100"></progress>',
            count=1, html=True,
        )
        self.assertContains(
            response,
            f'<label for="project-progress">{gettext("Project progress")}</label>',
            count=1, html=True,
        )
        percentage = gettext("%(percentage)s%%") % {"percentage": digits.en_to_fa(str(expected))}
        self.assertContains(response, f'<bdi dir="ltr">{percentage}</bdi>', count=1, html=True)
        html = response.content.decode()
        self.assertLess(html.index('id="project-progress"'), html.index('class="kanban-board"'))

    def test_empty_project_shows_zero_with_a_translated_accessible_label(self):
        response = self.client.get(self.board_url)

        self.assert_progress(response, 0)
        self.assertContains(response, '<bdi dir="ltr">\u06f0\u066a</bdi>', html=True)
        self.assertNotEqual(gettext("Project progress"), "Project progress")
        self.assertEqual(response.context["task_count"], 0)
        self.assertContains(response, "kanban-empty", count=3)

    def test_partial_progress_counts_only_completed_tasks_in_this_project_for_owner_and_member(self):
        for status in Task.Status.values:
            Task.objects.create(project=self.project, title=f"Local {status}", status=status)
        for owner in [self.member, self.outsider]:
            project = Project.objects.create(title=f"Other project {owner.pk}", owner=owner)
            Task.objects.create(project=project, title=f"Other done {owner.pk}", status=Task.Status.DONE)

        for actor in [self.owner, self.member]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                response = self.client.get(self.board_url)
                self.assert_progress(response, 33)
                self.assertEqual(response.context["task_count"], 3)
                self.assertEqual([len(column["tasks"]) for column in response.context["task_columns"]], [1, 1, 1])
                self.assertNotContains(response, "Other done")

    def test_status_changes_refresh_full_and_reopened_progress_without_changing_task_details(self):
        Task.objects.create(project=self.project, title="Already done", status=Task.Status.DONE)
        task = Task.objects.create(
            project=self.project, title="Finish report", assignee=self.member,
            start_date=date(2026, 3, 21), due_date=date(2026, 3, 22),
        )
        comment = create_task_comment(task=task, actor=self.member, body="Keep this discussion")
        fields = ("title", "assignee_id", "start_date", "due_date", "created_at")
        original = Task.objects.filter(pk=task.pk).values(*fields).get()
        self.assert_progress(self.client.get(self.board_url), 50)

        for status, expected in [
            (Task.Status.DONE, 100), (Task.Status.IN_PROGRESS, 50),
            (Task.Status.DONE, 100), (Task.Status.TODO, 50),
        ]:
            with self.subTest(status=status):
                response = self.client.post(
                    reverse("projects:update_task_status", args=[self.project.pk, task.pk]),
                    {"status": status}, follow=True,
                )
                self.assertRedirects(response, self.board_url)
                self.assert_progress(response, expected)
                self.assert_progress(self.client.get(self.board_url), expected)
                task.refresh_from_db()
                self.assertEqual(task.status, status)
                self.assertEqual(Task.objects.filter(pk=task.pk).values(*fields).get(), original)
                self.assertEqual(list(task.comments.all()), [comment])

    def test_creation_editing_and_invalid_creation_keep_the_board_progress_current(self):
        create_url = reverse("projects:create_task", args=[self.project.pk])
        response = self.client.post(create_url, {"title": "Completed task", "status": Task.Status.DONE}, follow=True)
        self.assertRedirects(response, self.board_url)
        self.assert_progress(response, 100)
        task = self.project.tasks.get()
        edit_url = reverse("projects:edit_task", args=[self.project.pk, task.pk])
        for status, expected in [(Task.Status.IN_PROGRESS, 0), (Task.Status.DONE, 100)]:
            with self.subTest(status=status):
                response = self.client.post(edit_url, {
                    "title": task.title, "status": status, "assignee": self.member.pk,
                    "start_date": "1405/01/01", "due_date": "1405/01/02",
                }, follow=True)
                self.assertRedirects(response, self.board_url)
                self.assert_progress(response, expected)

        response = self.client.post(create_url, {"title": "", "status": Task.Status.TODO})
        self.assertIn("title", response.context["task_form"].errors)
        self.assert_progress(response, 100)
        self.assertEqual(self.project.tasks.count(), 1)

    def test_guests_nonmembers_and_removed_members_cannot_read_project_progress(self):
        task = Task.objects.create(
            project=self.project, title="Private completed task", status=Task.Status.DONE,
            assignee=self.outsider,
        )
        self.client.logout()
        response = self.client.get(self.board_url)
        self.assertRedirects(response, f'{reverse("accounts:login")}?next={self.board_url}')
        self.assertNotContains(response, 'id="project-progress"', status_code=302)
        self.membership.delete()
        for actor in [self.outsider, self.member]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                response = self.client.get(self.board_url)
                self.assertEqual(response.status_code, 404)
                self.assertNotContains(response, 'id="project-progress"', status_code=404)
                self.assertNotContains(response, task.title, status_code=404)
                response = self.client.post(
                    reverse("projects:update_task_status", args=[self.project.pk, task.pk]),
                    {"status": Task.Status.TODO},
                )
                self.assertEqual(response.status_code, 404)
        task.refresh_from_db()
        self.assertEqual(task.status, Task.Status.DONE)


class TaskDetailTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="detail-owner")
        cls.member = User.objects.create_user(username="detail-member")
        cls.outsider = User.objects.create_user(username="detail-outsider")
        cls.project = Project.objects.create(title="Detail project", owner=cls.owner)
        cls.membership = ProjectMember.objects.create(project=cls.project, user=cls.member)
        cls.task = Task.objects.create(
            project=cls.project, title="Review schedule", assignee=cls.member,
            status=Task.Status.IN_PROGRESS,
            start_date=date(2026, 3, 21), due_date=date(2026, 3, 22),
        )
        cls.other_visible_project = Project.objects.create(title="Other board", owner=cls.member)
        cls.other_visible_task = Task.objects.create(
            project=cls.other_visible_project, title="Other board task",
        )
        cls.private_project = Project.objects.create(title="Private board", owner=cls.outsider)
        cls.private_task = Task.objects.create(
            project=cls.private_project, title="Private board task", assignee=cls.member,
        )

    def setUp(self):
        self.client.force_login(self.member)

    def detail_url(self, project=None, task=None):
        return reverse(
            "projects:task_detail",
            args=[(project or self.project).pk, (task or self.task).pk],
        )

    def test_owner_and_member_see_task_fields_with_jalali_dates(self):
        for actor in [self.owner, self.member]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                response = self.client.get(self.detail_url())

                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "projects/task_detail.html")
                self.assertEqual(response.context["project"], self.project)
                self.assertEqual(response.context["task"], self.task)
                self.assertContains(response, f"<h1>{self.task.title}</h1>", html=True)
                self.assertContains(response, self.project.title)
                self.assertContains(response, self.task.get_status_display())
                self.assertContains(response, f"<bdi>{self.member.username}</bdi>", html=True)
                self.assertContains(response, "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1")
                self.assertContains(response, "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f2")
                self.assertNotContains(response, "2026-03")
                self.assertNotContains(response, self.other_visible_task.title)
                self.assertNotContains(response, self.private_task.title)
                for label in ["Task details", "Status", "Assignee", "Start date", "Due date"]:
                    self.assertNotEqual(gettext(label), label)
                    self.assertContains(response, gettext(label))

    def test_unassigned_tasks_and_missing_dates_have_explicit_empty_states(self):
        for start_date, due_date in [
            (None, None), (date(2026, 3, 21), None), (None, date(2026, 3, 22)),
        ]:
            with self.subTest(start_date=start_date, due_date=due_date):
                task = Task.objects.create(
                    project=self.project, title="Optional fields",
                    start_date=start_date, due_date=due_date,
                )
                response = self.client.get(self.detail_url(task=task))
                self.assertContains(response, gettext("Unassigned"))
                if start_date is None and due_date is None:
                    self.assertContains(response, gettext("No dates set."))
                else:
                    self.assertContains(response, gettext("Not set"))
                    self.assertContains(response, format_jalali_date(start_date or due_date))
                self.assertNotContains(response, "2026-03")

    def test_board_and_dashboard_link_to_details_and_editing_still_works(self):
        detail_url = self.detail_url()
        edit_url = reverse("projects:edit_task", args=[self.project.pk, self.task.pk])
        board_url = reverse("projects:detail", args=[self.project.pk])
        response = self.client.get(board_url)
        self.assertContains(
            response,
            f'<a class="task-detail-link" href="{detail_url}">{self.task.title}</a>',
            html=True,
        )
        self.assertContains(response, f'href="{edit_url}"')
        response = self.client.get(reverse("dashboard:index"))
        self.assertContains(response, f'class="assigned-task-link" href="{detail_url}"')
        self.assertNotContains(response, self.private_task.title)

        response = self.client.get(detail_url)
        self.assertContains(response, f'href="{board_url}"')
        self.assertContains(
            response,
            f'<a class="button button-primary" href="{edit_url}">{gettext("Edit task")}</a>',
            html=True,
        )
        response = self.client.get(edit_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].instance, self.task)
        response = self.client.post(edit_url, {
            "title": "Updated schedule", "status": Task.Status.DONE,
            "assignee": self.owner.pk, "start_date": "1405/01/02", "due_date": "1405/01/03",
        })
        self.assertRedirects(response, board_url)
        self.task.refresh_from_db()
        response = self.client.get(detail_url)
        self.assertContains(response, "<h1>Updated schedule</h1>", html=True)
        self.assertContains(response, self.task.get_status_display())
        self.assertContains(response, f"<bdi>{self.owner.username}</bdi>", html=True)
        self.assertContains(response, format_jalali_date(date(2026, 3, 22)))
        self.assertContains(response, format_jalali_date(date(2026, 3, 23)))

    def test_missing_task_or_project_returns_not_found(self):
        missing_task_pk = Task.objects.latest("pk").pk + 1
        missing_project_pk = Project.objects.latest("pk").pk + 1
        for project_pk, task_pk in [
            (self.project.pk, missing_task_pk), (missing_project_pk, self.task.pk),
        ]:
            with self.subTest(project_pk=project_pk, task_pk=task_pk):
                response = self.client.get(
                    reverse("projects:task_detail", args=[project_pk, task_pk]),
                )
                self.assertEqual(response.status_code, 404)
                self.assertNotContains(response, self.task.title, status_code=404)

    def test_guest_is_redirected_to_login_with_the_details_destination(self):
        self.client.logout()
        response = self.client.get(self.detail_url())
        self.assertRedirects(response, f'{reverse("accounts:login")}?next={self.detail_url()}')

    def test_nonmembers_cannot_view_details_even_with_a_stale_assignment(self):
        for actor, project, task in [
            (self.outsider, self.project, self.task),
            (self.member, self.private_project, self.private_task),
        ]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                response = self.client.get(self.detail_url(project=project, task=task))
                self.assertEqual(response.status_code, 404)
                self.assertNotContains(response, task.title, status_code=404)

    def test_task_id_cannot_be_used_under_another_project(self):
        for project, task in [
            (self.project, self.other_visible_task),
            (self.other_visible_project, self.task),
            (self.project, self.private_task),
        ]:
            with self.subTest(project=project, task=task):
                response = self.client.get(self.detail_url(project=project, task=task))
                self.assertEqual(response.status_code, 404)
                self.assertNotContains(response, task.title, status_code=404)

    def test_removed_member_loses_details_access_and_user_content_is_escaped(self):
        self.task.title = '<script>alert("task")</script>'
        self.task.save(update_fields=["title"])
        response = self.client.get(self.detail_url())
        self.assertContains(response, "<h1>&lt;script&gt;alert(&quot;task&quot;)&lt;/script&gt;</h1>", html=True)
        self.assertNotContains(response, self.task.title)
        self.membership.delete()
        response = self.client.get(self.detail_url())
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, "&lt;script&gt;", status_code=404)

    def test_description_is_plain_text_visible_only_with_the_correct_task(self):
        first = gettext("Task description") + ' <script>alert("notes")</script> & API'
        last = "VeryLongText" * 100
        self.task.description = f"{first}\r\n\r\n{last}"
        self.task.save(update_fields=["description"])
        self.assertNotEqual(gettext("Task description"), "Task description")
        for actor in [self.owner, self.member]:
            self.client.force_login(actor)
            page = self.client.get(self.detail_url())
            self.assertContains(page, f'<dd dir="auto">{escape(first)}<br><br>{last}</dd>')
            self.assertNotContains(page, "<script>")
        for url in [
            self.detail_url(self.other_visible_project, self.other_visible_task),
            reverse("projects:detail", args=[self.project.pk]), reverse("dashboard:index"),
            reverse("projects:gantt", args=[self.project.pk]), reverse("projects:gantt_print", args=[self.project.pk]),
        ]:
            self.assertNotContains(self.client.get(url), last)
        self.membership.delete()
        edit_url = reverse("projects:edit_task", args=[self.project.pk, self.task.pk])
        for actor in [self.member, self.outsider]:
            self.client.force_login(actor)
            self.assertNotContains(self.client.get(self.detail_url()), last, status_code=404)
            self.assertNotContains(self.client.get(edit_url), last, status_code=404)
            response = self.client.post(edit_url, {"title": self.task.title, "description": "Blocked"})
            self.assertEqual(response.status_code, 404)
        self.assertEqual(Task.objects.get(pk=self.task.pk).description, self.task.description)


class TaskCommentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="comment-owner")
        cls.member = User.objects.create_user(username="comment-member")
        cls.outsider = User.objects.create_user(username="comment-outsider")
        cls.project = Project.objects.create(title="Comment project", owner=cls.owner)
        cls.membership = ProjectMember.objects.create(project=cls.project, user=cls.member)
        cls.task = Task.objects.create(
            project=cls.project, title="Discuss report", assignee=cls.member,
            start_date=date(2026, 3, 21), due_date=date(2026, 3, 22),
        )
        cls.other_project = Project.objects.create(title="Other project", owner=cls.member)
        cls.other_task = Task.objects.create(project=cls.other_project, title="Other discussion")
        cls.private_project = Project.objects.create(title="Private project", owner=cls.outsider)
        cls.private_task = Task.objects.create(
            project=cls.private_project, title="Private discussion", assignee=cls.member,
        )

    def setUp(self):
        self.client.force_login(self.member)

    def comment_url(self, project=None, task=None):
        return reverse(
            "projects:add_comment",
            args=[(project or self.project).pk, (task or self.task).pk],
        )

    def test_owner_and_member_can_submit_comments_without_changing_the_task(self):
        original = Task.objects.filter(pk=self.task.pk).values().get()
        for actor in [self.owner, self.member]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                before = timezone.now()
                response = self.client.post(self.comment_url(), {"body": "  Ready for review\nNext step  "})
                self.assertRedirects(
                    response, reverse("projects:task_detail", args=[self.project.pk, self.task.pk]),
                    fetch_redirect_response=False,
                )
                comment = self.task.comments.get(author=actor)
                self.assertEqual(comment.body, "Ready for review\nNext step")
                self.assertTrue(timezone.is_aware(comment.created_at))
                self.assertLessEqual(before, comment.created_at)
                self.assertLessEqual(comment.created_at, timezone.now())
                self.assertEqual(Task.objects.filter(pk=self.task.pk).values().get(), original)
                response = self.client.get(response.url)
                self.assertContains(response, gettext("Comment added."))
                self.assertNotEqual(gettext("Comment added."), "Comment added.")
                self.assertEqual(response.context["comment_form"]["body"].value(), None)
        self.assertEqual(Comment.objects.count(), 2)

    def test_posted_author_task_and_timestamp_cannot_override_server_values(self):
        for forged_task in [self.other_task, self.private_task]:
            with self.subTest(forged_task=forged_task):
                before = timezone.now()
                response = self.client.post(self.comment_url(), {
                    "body": "Server identity", "author": self.outsider.pk,
                    "author_id": self.outsider.pk, "task": forged_task.pk,
                    "task_id": forged_task.pk, "project": forged_task.project_id,
                    "created_at": "2000-01-01T00:00:00Z",
                })
                self.assertEqual(response.status_code, 302)
                comment = Comment.objects.latest("pk")
                self.assertEqual(comment.author, self.member)
                self.assertEqual(comment.task, self.task)
                self.assertGreaterEqual(comment.created_at, before)
        self.assertFalse(self.other_task.comments.exists())
        self.assertFalse(self.private_task.comments.exists())

    def test_empty_missing_and_whitespace_comments_show_a_field_error_without_saving(self):
        original = Task.objects.filter(pk=self.task.pk).values().get()
        for payload in [{}, {"body": ""}, {"body": " \t\n "}, {"body": "\u2003\u00a0"}]:
            with self.subTest(payload=payload):
                response = self.client.post(self.comment_url(), payload)
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "projects/task_detail.html")
                self.assertEqual(response.context["task"], self.task)
                self.assertEqual(
                    response.context["comment_form"].errors,
                    {"body": [gettext("Enter a comment.")]},
                )
                self.assertNotEqual(gettext("Enter a comment."), "Enter a comment.")
                self.assertContains(response, gettext("Enter a comment."))
                self.assertContains(response, 'aria-invalid="true"')
                self.assertContains(response, 'aria-describedby="id_body_error"')
                self.assertContains(response, 'id="id_body_error"')
                self.assertEqual(Task.objects.filter(pk=self.task.pk).values().get(), original)
                self.assertFalse(Comment.objects.exists())

    def test_nonmembers_and_removed_members_cannot_post_comments(self):
        for actor, project, task in [
            (self.outsider, self.project, self.task),
            (self.member, self.private_project, self.private_task),
        ]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                response = self.client.post(self.comment_url(project=project, task=task), {"body": "Blocked"})
                self.assertEqual(response.status_code, 404)
                self.assertNotContains(response, task.title, status_code=404)
        self.membership.delete()
        self.client.force_login(self.member)
        response = self.client.post(self.comment_url(), {"body": "Removed member"})
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Comment.objects.exists())

    def test_other_project_task_ids_and_missing_tasks_cannot_receive_comments(self):
        for project, task_pk in [
            (self.project, self.other_task.pk), (self.other_project, self.task.pk),
            (self.project, self.private_task.pk), (self.project, self.private_task.pk + 1),
        ]:
            with self.subTest(project=project, task_pk=task_pk):
                response = self.client.post(
                    reverse("projects:add_comment", args=[project.pk, task_pk]), {"body": "Blocked"},
                )
                self.assertEqual(response.status_code, 404)
                self.assertNotContains(response, self.task.title, status_code=404)
                self.assertFalse(Comment.objects.exists())

    def test_post_requires_authentication_csrf_and_post_method(self):
        self.assertEqual(self.client.get(self.comment_url()).status_code, 405)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.member)
        response = csrf_client.post(self.comment_url(), {"body": "Missing token"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Comment.objects.exists())

        detail_url = reverse("projects:task_detail", args=[self.project.pk, self.task.pk])
        response = csrf_client.get(detail_url)
        self.assertContains(response, f'action="{self.comment_url()}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, '<label for="id_body">', count=1)
        self.assertContains(response, gettext("Post comment"))
        self.assertEqual(tuple(response.context["comment_form"].fields), ("body",))
        response = csrf_client.post(self.comment_url(), {
            "body": "Valid token", "csrfmiddlewaretoken": csrf_client.cookies["csrftoken"].value,
        })
        self.assertRedirects(response, detail_url)
        self.assertEqual(Comment.objects.count(), 1)

        self.client.logout()
        response = self.client.post(self.comment_url(), {"body": "Guest comment"})
        self.assertRedirects(response, f'{reverse("accounts:login")}?next={self.comment_url()}')
        self.assertEqual(Comment.objects.count(), 1)

    def test_service_checks_membership_and_validates_body_before_saving(self):
        for actor in [self.outsider, AnonymousUser()]:
            with self.subTest(actor=actor):
                with self.assertRaises(PermissionDenied):
                    create_task_comment(task=self.task, actor=actor, body="Blocked")
        for body in ["", " \t\n ", "\u2003\u00a0", None]:
            with self.subTest(body=body):
                with self.assertRaises(ValidationError) as error:
                    create_task_comment(task=self.task, actor=self.member, body=body)
                self.assertIn("body", error.exception.message_dict)
        self.assertFalse(Comment.objects.exists())
        comment = create_task_comment(task=self.task, actor=self.owner, body="  Service comment\nLine two  ")
        self.assertEqual(comment.body, "Service comment\nLine two")
        self.assertEqual(comment.author, self.owner)
        self.assertEqual(comment.task, self.task)
        self.membership.delete()
        with self.assertRaises(PermissionDenied):
            create_task_comment(task=self.task, actor=self.member, body="Removed member")
        self.assertEqual(Comment.objects.count(), 1)


class TaskCommentDisplayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="discussion-owner")
        cls.member = User.objects.create_user(username="discussion-member")
        cls.outsider = User.objects.create_user(username="discussion-outsider")
        cls.project = Project.objects.create(title="Discussion project", owner=cls.owner)
        cls.membership = ProjectMember.objects.create(project=cls.project, user=cls.member)
        cls.task = Task.objects.create(project=cls.project, title="Discussion task")

    def setUp(self):
        self.client.force_login(self.member)

    def detail_url(self, project=None, task=None):
        return reverse(
            "projects:task_detail",
            args=[(project or self.project).pk, (task or self.task).pk],
        )

    def test_comments_show_authors_and_tehran_jalali_times_in_stable_chronological_order(self):
        later = Comment.objects.create(task=self.task, author=self.owner, body="After midnight")
        first = Comment.objects.create(task=self.task, author=self.member, body="Before midnight")
        tied = Comment.objects.create(task=self.task, author=self.owner, body="Same timestamp")
        Comment.objects.filter(pk=later.pk).update(
            created_at=datetime(2026, 3, 20, 20, 30, tzinfo=datetime_timezone.utc),
        )
        Comment.objects.filter(pk__in=[first.pk, tied.pk]).update(
            created_at=datetime(2026, 3, 20, 20, 29, tzinfo=datetime_timezone.utc),
        )
        with timezone.override("Asia/Tehran"):
            for actor in [self.owner, self.member]:
                with self.subTest(actor=actor):
                    self.client.force_login(actor)
                    response = self.client.get(self.detail_url())
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(list(response.context["comments"]), [first, tied, later])
                    html = response.content.decode()
                    positions = [html.index(f'id="comment-{comment.pk}"') for comment in [first, tied, later]]
                    self.assertEqual(positions, sorted(positions))
                    for author in [self.owner, self.member]:
                        self.assertContains(response, f"<strong><bdi>{author.username}</bdi></strong>", html=True)
                    self.assertContains(response, "\u06f1\u06f4\u06f0\u06f4/\u06f1\u06f2/\u06f2\u06f9 \u06f2\u06f3:\u06f5\u06f9", count=2)
                    self.assertContains(response, "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1 \u06f0\u06f0:\u06f0\u06f0", count=1)
                    self.assertNotContains(response, "2026-03")
                    self.assertNotContains(response, gettext("No comments yet."))

    def test_comment_text_and_author_are_escaped_and_line_breaks_are_preserved(self):
        author = User.objects.create_user(username='<b onclick="alert(1)">author</b>')
        body = '<script>alert("comment")</script>\n<img src=x onerror=alert(1)>\n& final line'
        create_task_comment(task=self.task, actor=self.member, body=body)
        Comment.objects.filter(task=self.task).update(author=author)
        response = self.client.get(self.detail_url())
        self.assertContains(
            response,
            '<p class="task-comment-body" dir="auto">&lt;script&gt;alert(&quot;comment&quot;)&lt;/script&gt;'
            '<br>&lt;img src=x onerror=alert(1)&gt;<br>&amp; final line</p>',
            html=True,
        )
        self.assertContains(response, "&lt;b onclick=&quot;alert(1)&quot;&gt;author&lt;/b&gt;")
        self.assertNotContains(response, '<script>alert("comment")</script>')
        self.assertNotContains(response, '<img src=x onerror=alert(1)>')
        self.assertNotContains(response, '<b onclick="alert(1)">')

    def test_empty_discussion_has_a_translated_message_and_comment_form(self):
        response = self.client.get(self.detail_url())
        self.assertContains(response, gettext("Comments"))
        self.assertContains(response, gettext("No comments yet."))
        self.assertNotEqual(gettext("Comments"), "Comments")
        self.assertNotEqual(gettext("No comments yet."), "No comments yet.")
        self.assertNotContains(response, '<ol class="task-comment-list"')
        self.assertContains(response, 'name="body"')
        self.assertFalse(response.context["comment_form"].is_bound)

    def test_invalid_comment_keeps_the_discussion_and_can_be_corrected(self):
        existing = create_task_comment(task=self.task, actor=self.owner, body="Keep this discussion")
        comment_url = reverse("projects:add_comment", args=[self.project.pk, self.task.pk])
        response = self.client.post(comment_url, {"body": " \n "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["comments"]), [existing])
        self.assertContains(response, existing.body)
        self.assertContains(response, gettext("Enter a comment."))
        self.assertContains(response, 'aria-describedby="id_body_error"')
        self.assertContains(response, 'aria-invalid="true"')
        self.assertTrue(response.context["comment_form"].is_bound)
        self.assertEqual(Comment.objects.count(), 1)

        response = self.client.post(comment_url, {"body": "Corrected comment\nNext line"}, follow=True)
        self.assertRedirects(response, self.detail_url())
        self.assertContains(response, gettext("Comment added."))
        self.assertContains(response, existing.body)
        self.assertContains(response, "Corrected comment<br>Next line", html=True)
        self.assertEqual(Comment.objects.count(), 2)
        self.assertFalse(response.context["comment_form"].is_bound)

    def test_comments_are_scoped_to_the_task_on_details_and_invalid_submission(self):
        own_comment = create_task_comment(task=self.task, actor=self.owner, body="Visible discussion")
        same_project_task = Task.objects.create(project=self.project, title="Separate task")
        other_project = Project.objects.create(title="Other visible project", owner=self.member)
        private_project = Project.objects.create(title="Private discussion project", owner=self.outsider)
        hidden_comments = [
            Comment.objects.create(task=same_project_task, author=self.owner, body="Separate task comment"),
        ]
        for project, author in [(other_project, self.member), (private_project, self.outsider)]:
            task = Task.objects.create(project=project, title="Other task", assignee=self.member)
            hidden_comments.append(Comment.objects.create(task=task, author=author, body=f"Hidden {project.pk}"))
        for response in [
            self.client.get(self.detail_url()),
            self.client.post(reverse("projects:add_comment", args=[self.project.pk, self.task.pk]), {"body": ""}),
        ]:
            with self.subTest(path=response.wsgi_request.path):
                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.context["comments"]), [own_comment])
                self.assertContains(response, own_comment.body)
                for comment in hidden_comments:
                    self.assertNotContains(response, comment.body)
                    self.assertNotContains(response, f'id="comment-{comment.pk}"')
        response = self.client.get(self.detail_url(project=other_project))
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, own_comment.body, status_code=404)

    def test_guest_nonmember_and_removed_member_cannot_read_existing_comments(self):
        comment = create_task_comment(task=self.task, actor=self.member, body="Members only comment")
        self.client.logout()
        response = self.client.get(self.detail_url())
        self.assertRedirects(response, f'{reverse("accounts:login")}?next={self.detail_url()}')
        self.client.force_login(self.outsider)
        response = self.client.get(self.detail_url())
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, comment.body, status_code=404)
        self.client.force_login(self.owner)
        self.client.post(reverse("projects:remove_member", args=[self.project.pk, self.membership.pk]))
        self.client.force_login(self.member)
        response = self.client.get(self.detail_url())
        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, comment.body, status_code=404)
        self.client.force_login(self.owner)
        response = self.client.get(self.detail_url())
        self.assertContains(response, comment.body)
        self.assertContains(response, self.member.username)
        self.assertEqual(Comment.objects.count(), 1)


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
            {
                "title": "Edited task", "status": Task.Status.IN_PROGRESS, "assignee": "",
                "start_date": "1405/09/19", "due_date": "1405/09/24",
            },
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

    def test_model_reports_invalid_date_values_on_the_relevant_fields(self):
        for invalid_date in [123, True, [], {}, "2026-02-30", "1405/01/01"]:
            with self.subTest(invalid_date=invalid_date):
                task = Task(
                    project=self.project, title="Invalid model dates",
                    start_date=invalid_date, due_date=invalid_date,
                )
                with self.assertRaises(ValidationError) as error:
                    task.full_clean()
                self.assertEqual(error.exception.message_dict, {
                    "start_date": [gettext("Enter a valid date.")],
                    "due_date": [gettext("Enter a valid date.")],
                })

    def test_services_reject_invalid_dates_and_restore_the_task_before_reuse(self):
        fields = ("title", "status", "assignee_id", "start_date", "due_date")
        original = Task.objects.filter(pk=self.task.pk).values(*fields).get()
        for changes, error_field in [
            ({"start_date": "2026-02-30"}, "start_date"),
            ({"due_date": "1405/01/01"}, "due_date"),
            ({"start_date": 123}, "start_date"),
            ({"due_date": []}, "due_date"),
            ({"due_date": date(2026, 12, 9)}, "due_date"),
            ({"start_date": date(2026, 12, 16)}, "due_date"),
        ]:
            with self.subTest(changes=changes):
                with self.assertRaises(ValidationError) as error:
                    create_project_task(
                        project=self.project, actor=self.member, title="Invalid dates",
                        **({"start_date": self.task.start_date, "due_date": self.task.due_date} | changes),
                    )
                self.assertIn(error_field, error.exception.message_dict)
                self.assertEqual(self.project.tasks.count(), 1)

                with self.assertRaises(ValidationError) as error:
                    update_project_task(
                        task=self.task, actor=self.member, title="Invalid update",
                        status=Task.Status.DONE, assignee=None, **changes,
                    )
                self.assertIn(error_field, error.exception.message_dict)
                self.assertEqual({name: getattr(self.task, name) for name in fields}, original)
                self.assertEqual(Task.objects.filter(pk=self.task.pk).values(*fields).get(), original)

        change_task_status(task=self.task, actor=self.member, new_status=Task.Status.IN_PROGRESS)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, original["title"])
        self.assertEqual(self.task.assignee_id, original["assignee_id"])
        self.assertEqual(self.task.start_date, original["start_date"])
        self.assertEqual(self.task.due_date, original["due_date"])

    def test_standard_model_dates_and_service_empty_dates_are_normalized(self):
        task = create_project_task(
            project=self.project, actor=self.member, title="Standard model dates",
            start_date="2026-03-21", due_date="2026-03-21",
        )
        self.assertEqual(task.start_date, date(2026, 3, 21))
        self.assertEqual(task.due_date, date(2026, 3, 21))
        update_project_task(
            task=task, actor=self.member, title=task.title, status=task.status,
            assignee=None, start_date="", due_date="",
        )
        task.refresh_from_db()
        self.assertIsNone(task.start_date)
        self.assertIsNone(task.due_date)


class JalaliConversionTests(SimpleTestCase):
    def test_known_dates_round_trip_with_persian_and_english_digits(self):
        field = JalaliDateField(required=False)
        for value, expected in [
            ("1405/01/01", date(2026, 3, 21)),
            ("\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1", date(2026, 3, 21)),
            ("1405/\u06f0\u06f1/01", date(2026, 3, 21)),
            (" 1405/1/1 ", date(2026, 3, 21)),
            ("1404/12/29", date(2026, 3, 20)),
        ]:
            with self.subTest(value=value):
                self.assertEqual(field.clean(value), expected)
                self.assertEqual(field.clean(field.prepare_value(expected)), expected)
        self.assertEqual(field.prepare_value(date(2026, 3, 21)), "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1")
        self.assertIsNone(field.clean("   "))
        self.assertIsNone(field.clean(None))

    def test_datetime_display_uses_tehran_day_at_year_boundary(self):
        timestamp = datetime(2026, 3, 20, 21, 0, tzinfo=datetime_timezone.utc)
        self.assertEqual(format_jalali_date(timestamp), "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1")
        self.assertEqual(format_jalali_datetime(timestamp), "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1 \u06f0\u06f0:\u06f3\u06f0")
        self.assertEqual(format_jalali_date(date(2026, 3, 20)), "\u06f1\u06f4\u06f0\u06f4/\u06f1\u06f2/\u06f2\u06f9")

    def test_invalid_calendar_dates_and_formats_are_rejected_in_both_digit_sets(self):
        field = JalaliDateField(required=False)
        for invalid_date in [
            "1404/12/30", "1400/12/30", "1405/07/31", "1405/01/32",
            "1405/00/01", "1405/13/01", "1405/01/00", "0000/01/01",
            "9999/01/01", "1405-01-01", "1405/1", "1405/1/1/1",
            "1405/ 1/1", "not a date",
        ]:
            for value in [invalid_date, digits.en_to_fa(invalid_date)]:
                with self.subTest(value=value):
                    with self.assertRaises(ValidationError) as error:
                        field.clean(value)
                    self.assertEqual(error.exception.code, "invalid")
                    self.assertEqual(error.exception.messages, [gettext(field.error_messages["invalid"])])

    def test_non_text_inputs_are_validation_errors_instead_of_runtime_errors(self):
        field = JalaliDateField(required=False)
        for invalid_date in [123, True, [], {}, b"1405/01/01"]:
            with self.subTest(invalid_date=invalid_date):
                with self.assertRaises(ValidationError):
                    field.clean(invalid_date)


class JalaliTaskWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="jalali-owner")
        cls.member = User.objects.create_user(username="jalali-member")
        cls.project = Project.objects.create(title="Jalali project", owner=cls.owner)
        ProjectMember.objects.create(project=cls.project, user=cls.member)
        cls.task = Task.objects.create(
            project=cls.project, title="Nowruz task", assignee=cls.member,
            start_date=date(2026, 3, 21), due_date=date(2026, 3, 22),
        )

    def setUp(self):
        self.client.force_login(self.member)

    def test_create_accepts_both_digit_sets_and_edit_initial_value_is_jalali(self):
        for start, due in [
            ("1405/01/01", "1405/01/02"),
            ("\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1", "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f2"),
        ]:
            with self.subTest(start=start):
                response = self.client.post(
                    reverse("projects:create_task", args=[self.project.pk]),
                    {"title": "Created with dates", "assignee": self.member.pk,
                     "start_date": start, "due_date": due},
                )
                self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
                task = self.project.tasks.latest("pk")
                self.assertEqual(task.start_date, date(2026, 3, 21))
                self.assertEqual(task.due_date, date(2026, 3, 22))
                edit_url = reverse("projects:edit_task", args=[self.project.pk, task.pk])
                response = self.client.get(edit_url)
                self.assertContains(response, 'value="\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1"')
                self.assertContains(response, 'value="\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f2"')
                self.assertNotContains(response, "2026-03")
                self.assertContains(response, 'aria-describedby="id_start_date_helptext"')
                self.assertContains(response, 'id="id_start_date_helptext"')
                response = self.client.post(edit_url, {
                    "title": task.title, "status": task.status, "assignee": self.member.pk,
                    "start_date": response.context["form"]["start_date"].value(),
                    "due_date": response.context["form"]["due_date"].value(),
                })
                self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
                task.refresh_from_db()
                self.assertEqual(task.start_date, date(2026, 3, 21))
                self.assertEqual(task.due_date, date(2026, 3, 22))

    def test_edit_reschedules_and_can_clear_dates(self):
        edit_url = reverse("projects:edit_task", args=[self.project.pk, self.task.pk])
        for start, due, expected_start, expected_due in [
            ("1405/01/02", "1405/01/03", date(2026, 3, 22), date(2026, 3, 23)),
            ("", "1405/01/03", None, date(2026, 3, 23)),
            ("", "", None, None),
        ]:
            with self.subTest(start=start, due=due):
                response = self.client.post(edit_url, {
                    "title": self.task.title, "status": Task.Status.TODO,
                    "assignee": self.member.pk, "start_date": start, "due_date": due,
                })
                self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
                self.task.refresh_from_db()
                self.assertEqual(self.task.start_date, expected_start)
                self.assertEqual(self.task.due_date, expected_due)

    def test_board_and_dashboard_show_jalali_dates_and_empty_states(self):
        Task.objects.create(project=self.project, title="Unscheduled task", assignee=self.member)
        Task.objects.create(
            project=self.project, title="Deadline only", assignee=self.member,
            due_date=date(2026, 3, 22),
        )
        for url in [
            reverse("projects:detail", args=[self.project.pk]), reverse("dashboard:index"),
        ]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1")
                self.assertContains(response, "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f2")
                self.assertContains(response, gettext("No dates set."))
                self.assertContains(response, gettext("Not set"))
                self.assertNotContains(response, "2026-03")

    def test_invalid_date_submission_shows_field_error_and_keeps_saved_data(self):
        edit_url = reverse("projects:edit_task", args=[self.project.pk, self.task.pk])
        for invalid_date in ["1405/13/01", "1405-01-01"]:
            with self.subTest(invalid_date=invalid_date):
                response = self.client.post(edit_url, {
                    "title": "Invalid change", "status": Task.Status.DONE,
                    "assignee": "", "start_date": invalid_date, "due_date": "1405/01/02",
                })
                self.assertEqual(response.status_code, 200)
                self.assertIn("start_date", response.context["form"].errors)
                self.assertContains(response, gettext(JalaliDateField.default_error_messages["invalid"]))
                self.assertContains(response, 'aria-invalid="true"')
                self.assertContains(response, 'id="id_start_date_error"')
                self.assertContains(response, 'aria-describedby="id_start_date_helptext id_start_date_error"')
                self.assertContains(response, f'value="{invalid_date}"')
                self.task.refresh_from_db()
                self.assertEqual(self.task.title, "Nowruz task")
                self.assertEqual(self.task.status, Task.Status.TODO)
                self.assertEqual(self.task.assignee, self.member)
                self.assertEqual(self.task.start_date, date(2026, 3, 21))

    def test_dates_do_not_bypass_project_access(self):
        outsider = User.objects.create_user(username="jalali-outsider")
        other_project = Project.objects.create(title="Private project", owner=outsider)
        payload = {
            "title": "Blocked", "status": Task.Status.DONE, "assignee": "",
            "start_date": "1405/01/01", "due_date": "1405/01/02",
        }
        self.client.force_login(outsider)
        for project in [self.project, other_project]:
            with self.subTest(project=project):
                response = self.client.post(
                    reverse("projects:edit_task", args=[project.pk, self.task.pk]), payload,
                )
                self.assertEqual(response.status_code, 404)
        response = self.client.post(
            reverse("projects:create_task", args=[self.project.pk]), payload,
        )
        self.assertEqual(response.status_code, 404)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, "Nowruz task")
        self.assertEqual(self.task.due_date, date(2026, 3, 22))

    def test_admin_dates_use_the_same_jalali_conversion(self):
        admin_user = User.objects.create_superuser(username="date-admin", password="test-pass-123")
        self.client.force_login(admin_user)
        response = self.client.get(reverse("admin:projects_task_change", args=[self.task.pk]))
        self.assertEqual(response.status_code, 200)
        form = response.context["adminform"].form
        self.assertIsInstance(form.fields["start_date"], JalaliDateField)
        self.assertContains(response, 'value="\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1"')
        self.assertEqual(form.fields["start_date"].widget.input_type, "text")

        response = self.client.get(reverse("admin:projects_project_change", args=[self.project.pk]))
        task_formset = response.context["inline_admin_formsets"][0].formset
        self.assertIsInstance(task_formset.forms[0].fields["due_date"], JalaliDateField)
        self.assertContains(response, 'value="\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f2"')

        Project.objects.filter(pk=self.project.pk).update(
            created_at=datetime(2026, 3, 20, 21, 0, tzinfo=datetime_timezone.utc),
        )
        response = self.client.get(reverse("admin:projects_project_changelist"))
        self.assertContains(response, "\u06f1\u06f4\u06f0\u06f5/\u06f0\u06f1/\u06f0\u06f1 \u06f0\u06f0:\u06f3\u06f0")

    def test_invalid_intervals_and_dates_in_create_and_edit_keep_saved_data(self):
        fields = ("title", "status", "assignee_id", "start_date", "due_date")
        original = Task.objects.filter(pk=self.task.pk).values(*fields).get()
        cases = [
            ({"start_date": "1405/01/03", "due_date": "1405/01/02"}, "due_date"),
        ]
        for field_name in ["start_date", "due_date"]:
            for invalid_date in ["1404/12/30", "1405/07/31", "1405/13/01", "1405/01/00"]:
                cases.append(({field_name: invalid_date}, field_name))

        for changes, error_field in cases:
            for convert_digits in [str, digits.en_to_fa]:
                for action, url in [
                    ("create", reverse("projects:create_task", args=[self.project.pk])),
                    ("edit", reverse("projects:edit_task", args=[self.project.pk, self.task.pk])),
                ]:
                    with self.subTest(changes=changes, digits=convert_digits, action=action):
                        dates = {"start_date": "1405/01/01", "due_date": "1405/01/02"} | changes
                        response = self.client.post(url, {
                            "title": "Rejected change", "status": Task.Status.DONE, "assignee": "",
                            **{name: convert_digits(value) for name, value in dates.items()},
                        })
                        self.assertEqual(response.status_code, 200)
                        form = response.context["task_form" if action == "create" else "form"]
                        self.assertEqual(set(form.errors), {error_field})
                        message = (
                            gettext("Due date cannot be before the start date.")
                            if len(changes) == 2
                            else gettext(JalaliDateField.default_error_messages["invalid"])
                        )
                        self.assertEqual(form.errors[error_field], [message])
                        self.assertContains(response, message)
                        self.assertContains(response, f'id="id_{error_field}_error"')
                        self.assertContains(response, 'aria-invalid="true"')
                        self.assertEqual(self.project.tasks.count(), 1)
                        self.assertEqual(Task.objects.filter(pk=self.task.pk).values(*fields).get(), original)

    def test_leap_day_single_day_and_incomplete_ranges_can_be_created_and_edited(self):
        for start_date, due_date, expected_start, expected_due in [
            ("1399/12/30", "1399/12/30", date(2021, 3, 20), date(2021, 3, 20)),
            ("1403/12/30", "1404/01/01", date(2025, 3, 20), date(2025, 3, 21)),
            ("1404/12/29", "", date(2026, 3, 20), None),
            ("", "1405/01/01", None, date(2026, 3, 21)),
            ("   ", "", None, None),
        ]:
            for convert_digits in [str, digits.en_to_fa]:
                with self.subTest(start_date=start_date, due_date=due_date, digits=convert_digits):
                    payload = {
                        "title": "Valid interval", "status": Task.Status.IN_PROGRESS,
                        "assignee": self.member.pk, "start_date": convert_digits(start_date),
                        "due_date": convert_digits(due_date),
                    }
                    response = self.client.post(
                        reverse("projects:create_task", args=[self.project.pk]), payload,
                    )
                    self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
                    created = self.project.tasks.latest("pk")
                    self.assertEqual(created.start_date, expected_start)
                    self.assertEqual(created.due_date, expected_due)

                    response = self.client.post(
                        reverse("projects:edit_task", args=[self.project.pk, self.task.pk]), payload,
                    )
                    self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
                    self.task.refresh_from_db()
                    self.assertEqual(self.task.start_date, expected_start)
                    self.assertEqual(self.task.due_date, expected_due)


class TaskOverdueTests(SimpleTestCase):
    def test_overdue_uses_the_tehran_day_and_ignores_completed_or_undated_tasks(self):
        today = date(2026, 3, 21)
        with timezone.override("Asia/Tehran"):
            with patch("django.utils.timezone.now") as clock:
                clock.return_value = datetime(2026, 3, 20, 20, 29, tzinfo=datetime_timezone.utc)
                task = Task(title="Midnight deadline", due_date=today - timedelta(days=1))
                self.assertFalse(task.is_overdue())

                clock.return_value = datetime(2026, 3, 20, 20, 30, tzinfo=datetime_timezone.utc)
                self.assertTrue(task.is_overdue())
                for due_date, status, expected in [
                    (today - timedelta(days=1), Task.Status.TODO, True),
                    (today - timedelta(days=1), Task.Status.IN_PROGRESS, True),
                    (today - timedelta(days=1), Task.Status.DONE, False),
                    (today, Task.Status.TODO, False),
                    (today + timedelta(days=1), Task.Status.IN_PROGRESS, False),
                    (None, Task.Status.TODO, False),
                ]:
                    with self.subTest(due_date=due_date, status=status):
                        task = Task(title="Deadline", due_date=due_date, status=status)
                        self.assertEqual(task.is_overdue(), expected)


class OverdueTaskWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="overdue-owner")
        cls.member = User.objects.create_user(username="overdue-member")
        cls.outsider = User.objects.create_user(username="overdue-outsider")
        cls.project = Project.objects.create(title="Deadline project", owner=cls.owner)
        cls.membership = ProjectMember.objects.create(project=cls.project, user=cls.member)
        cls.overdue_task = Task.objects.create(
            project=cls.project, title="Late task", assignee=cls.member,
            due_date=date(2026, 3, 20),
        )
        Task.objects.create(
            project=cls.project, title="Due today", assignee=cls.member,
            due_date=date(2026, 3, 21),
        )
        Task.objects.create(
            project=cls.project, title="Due tomorrow", assignee=cls.member,
            due_date=date(2026, 3, 22),
        )
        Task.objects.create(project=cls.project, title="No deadline", assignee=cls.member)
        Task.objects.create(
            project=cls.project, title="Already done", assignee=cls.member,
            due_date=date(2026, 3, 20), status=Task.Status.DONE,
        )
        private_project = Project.objects.create(title="Private deadlines", owner=cls.outsider)
        Task.objects.create(
            project=private_project, title="Private late task", assignee=cls.member,
            due_date=date(2026, 3, 20),
        )

    def setUp(self):
        self.client.force_login(self.member)

    @patch("django.utils.timezone.now")
    def test_board_and_dashboard_update_the_warning_after_status_changes(self, clock):
        clock.return_value = datetime(2026, 3, 20, 21, 0, tzinfo=datetime_timezone.utc)
        board_url = reverse("projects:detail", args=[self.project.pk])
        dashboard_url = reverse("dashboard:index")
        warning = f'<p class="task-overdue">{gettext("Overdue")}</p>'
        self.assertNotEqual(gettext("Overdue"), "Overdue")
        for status, expected_warnings in [
            (Task.Status.TODO, 1), (Task.Status.IN_PROGRESS, 1),
            (Task.Status.DONE, 0), (Task.Status.TODO, 1),
        ]:
            with self.subTest(status=status):
                response = self.client.post(
                    reverse("projects:update_task_status", args=[self.project.pk, self.overdue_task.pk]),
                    {"status": status},
                )
                self.assertRedirects(response, board_url)
                for url in [board_url, dashboard_url]:
                    with self.subTest(url=url):
                        response = self.client.get(url)
                        if expected_warnings:
                            self.assertContains(response, warning, count=expected_warnings, html=True)
                        else:
                            self.assertNotContains(response, 'class="task-overdue"')
                        self.assertNotContains(response, "Private late task")
                        self.assertNotContains(response, "2026-03")
                if status == Task.Status.DONE:
                    self.assertNotContains(response, self.overdue_task.title)
        self.overdue_task.refresh_from_db()
        self.assertEqual(self.overdue_task.due_date, date(2026, 3, 20))

    @patch("django.utils.timezone.now")
    def test_removed_members_cannot_see_overdue_project_data(self, clock):
        clock.return_value = datetime(2026, 3, 20, 21, 0, tzinfo=datetime_timezone.utc)
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("projects:remove_member", args=[self.project.pk, self.membership.pk]),
        )
        self.assertRedirects(response, reverse("projects:detail", args=[self.project.pk]))
        self.client.force_login(self.member)
        response = self.client.get(reverse("projects:detail", args=[self.project.pk]))
        self.assertEqual(response.status_code, 404)
        response = self.client.get(reverse("dashboard:index"))
        self.assertNotContains(response, self.overdue_task.title)
        self.assertNotContains(response, "Private late task")
        self.assertNotContains(response, 'class="task-overdue"')


class GanttTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="gantt-owner")
        cls.member = User.objects.create_user(username="gantt-member")
        cls.outsider = User.objects.create_user(username="gantt-outsider")
        cls.project = Project.objects.create(title="Gantt project", owner=cls.owner)
        cls.membership = ProjectMember.objects.create(project=cls.project, user=cls.member)
        cls.url = reverse("projects:gantt", args=[cls.project.pk])
        cls.print_url = reverse("projects:gantt_print", args=[cls.project.pk])
        cls.board_url = reverse("projects:detail", args=[cls.project.pk])

    def setUp(self):
        self.client.force_login(self.member)


class GanttDataTests(GanttTestCase):
    def test_empty_project_has_no_timeline_and_links_back_to_the_board(self):
        board = self.client.get(self.board_url)
        self.assertContains(board, f'href="{self.url}"')
        self.assertContains(board, gettext("View Gantt schedule"))
        self.assertEqual(board.context["progress_percentage"], 0)

        response = self.client.get(self.url)
        self.assertContains(response, f'href="{self.board_url}"')
        self.assertContains(response, gettext("This project has no tasks yet."))
        self.assertNotContains(response, gettext("Schedule range"))
        self.assertNotContains(response, 'class="gantt-chart"')
        self.assertNotContains(response, 'id="gantt-list-mode"')
        self.assertEqual(response.context["scheduled_tasks"], [])
        self.assertEqual(response.context["tasks_without_complete_range"], [])
        self.assertEqual(response.context["time_range"], {
            "start_date": None, "end_date": None, "day_count": 0,
        })

    def test_incomplete_dates_are_listed_without_extending_a_one_day_schedule(self):
        undated = self.project.tasks.create(title="No dates")
        start_only = self.project.tasks.create(title="Start only", start_date=date(2025, 1, 1))
        due_only = self.project.tasks.create(title="Due only", due_date=date(2027, 1, 1))
        day = date(2026, 3, 21)
        one_day = self.project.tasks.create(title="One day", start_date=day, due_date=day)

        response = self.client.get(self.url)
        self.assertEqual(response.context["time_range"], {
            "start_date": day, "end_date": day, "day_count": 1,
        })
        row, = response.context["scheduled_tasks"]
        self.assertEqual(row["id"], one_day.pk)
        self.assertEqual((row["start_offset_days"], row["end_offset_days"], row["duration_days"]), (0, 0, 1))
        self.assertContains(response, 'data-duration-days="1"', count=1)
        self.assertContains(response, 'style="--days: 1"')
        self.assertContains(response, 'class="gantt-bar"', count=1)
        self.assertContains(response, 'style="--offset: 0; --duration: 1"')
        self.assertContains(response, 'class="gantt-ruler"', count=1)
        self.assertContains(response, 'style="--offset: 0"', count=1)
        self.assertContains(response, digits.en_to_fa("1405/01/01"))
        self.assertNotContains(response, "2026-03-21")

        heading = gettext("Tasks without a complete date range")
        self.assertNotEqual(heading, "Tasks without a complete date range")
        scheduled, separator, incomplete = response.content.decode().partition(f"<h2>{heading}</h2>")
        self.assertTrue(separator)
        self.assertIn(one_day.title, scheduled)
        self.assertNotIn(one_day.title, incomplete)
        missing = [undated, start_only, due_only]
        self.assertEqual(
            [(row["id"], row["title"]) for row in response.context["tasks_without_complete_range"]],
            [(task.pk, task.title) for task in missing],
        )
        for task in missing:
            self.assertIn(task.title, incomplete)
            self.assertNotIn(task.title, scheduled)
        self.assertEqual(incomplete.count(undated.get_status_display()), 3)

    def test_scheduled_tasks_have_stable_date_order_and_inclusive_day_offsets(self):
        start = date(2026, 3, 21)
        later = self.project.tasks.create(
            title="Later", start_date=date(2026, 3, 23), due_date=date(2026, 3, 24),
        )
        longest = self.project.tasks.create(title="Longest", start_date=start, due_date=date(2026, 3, 27))
        first = self.project.tasks.create(title="First", start_date=start, due_date=start)
        tied = self.project.tasks.create(title="Tied", start_date=start, due_date=start)

        data = build_gantt_data(actor=self.owner, project_id=self.project.pk)
        self.assertEqual(data["day_scale"], {
            "unit": "day", "days_per_unit": 1, "duration_includes_end_date": True,
        })
        self.assertEqual(data["time_range"], {
            "start_date": start, "end_date": date(2026, 3, 27), "day_count": 7,
        })
        self.assertEqual([
            (row["id"], row["start_offset_days"], row["end_offset_days"], row["duration_days"])
            for row in data["scheduled_tasks"]
        ], [(first.pk, 0, 0, 1), (tied.pk, 0, 0, 1), (longest.pk, 0, 6, 7), (later.pk, 2, 3, 2)])

    def test_only_incomplete_tasks_have_no_range_until_a_valid_edit(self):
        task = self.project.tasks.create(
            title="<b>Report</b>", start_date=date(2026, 3, 20), status=Task.Status.DONE,
        )
        comment = create_task_comment(task=task, actor=self.member, body="Keep this comment")
        edit_url = reverse("projects:edit_task", args=[self.project.pk, task.pk])
        fields = {"title": task.title, "status": task.status, "start_date": "1404/12/29"}
        invalid = self.client.post(edit_url, {**fields, "due_date": "1404/12/28"})
        self.assertIn("due_date", invalid.context["form"].errors)
        response = self.client.get(self.url)
        self.assertContains(response, gettext("No tasks have a complete date range to display."))
        self.assertNotContains(response, 'class="gantt-chart"')
        self.assertContains(response, "&lt;b&gt;Report&lt;/b&gt;")
        self.assertNotContains(response, task.title)
        self.assertNotContains(response, gettext("Schedule range"))
        self.assertEqual(response.context["time_range"]["day_count"], 0)
        self.assertEqual(response.context["scheduled_tasks"], [])

        board = self.client.post(edit_url, {**fields, "due_date": "1405/01/01"}, follow=True)
        self.assertRedirects(board, self.board_url)
        self.assertEqual(board.context["progress_percentage"], 100)
        response = self.client.get(self.url)
        self.assertEqual(response.context["tasks_without_complete_range"], [])
        self.assertEqual(response.context["time_range"], {
            "start_date": date(2026, 3, 20), "end_date": date(2026, 3, 21), "day_count": 2,
        })
        row, = response.context["scheduled_tasks"]
        self.assertEqual((row["id"], row["status"]), (task.pk, Task.Status.DONE))
        self.assertContains(response, digits.en_to_fa("1404/12/29"))
        self.assertContains(response, digits.en_to_fa("1405/01/01"))
        self.assertNotContains(response, task.title)
        self.assertNotContains(response, comment.body)
        self.assertEqual(task.comments.get(), comment)

    def test_owner_and_member_see_only_the_requested_projects_tasks_and_dates(self):
        local = self.project.tasks.create(
            title="This project schedule", start_date=date(2026, 3, 21), due_date=date(2026, 3, 22),
        )
        shared = Project.objects.create(title="Other shared project", owner=self.member)
        ProjectMember.objects.create(project=shared, user=self.owner)
        private = Project.objects.create(title="Private project", owner=self.outsider)
        for other in [shared, private]:
            other.tasks.create(title="Other scheduled task", start_date=date(2020, 1, 1), due_date=date(2030, 1, 1))
            other.tasks.create(title="Other undated task")

        for actor in [self.owner, self.member]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                response = self.client.get(self.url, {"project_id": shared.pk})
                self.assertEqual(response.context["project"], self.project)
                self.assertEqual([row["id"] for row in response.context["scheduled_tasks"]], [local.pk])
                self.assertEqual(response.context["tasks_without_complete_range"], [])
                self.assertEqual(response.context["time_range"]["day_count"], 2)
                self.assertContains(response, local.title)
                self.assertNotContains(response, "Other scheduled task")
                self.assertNotContains(response, "Other undated task")

    def test_guests_nonmembers_and_removed_members_cannot_read_gantt_data(self):
        task = self.project.tasks.create(
            title="Private scheduled task", assignee=self.outsider,
            start_date=date(2026, 3, 21), due_date=date(2026, 3, 22),
        )
        incomplete = self.project.tasks.create(title="Private incomplete task")
        invalid = self.project.tasks.create(title="Private invalid task", start_date=date.min, due_date=date.min)
        self.assertContains(self.client.get(self.url), task.title)
        self.membership.delete()
        for actor in [self.member, self.outsider, AnonymousUser()]:
            with self.subTest(actor=actor):
                with self.assertRaises(Project.DoesNotExist):
                    build_gantt_data(actor=actor, project_id=self.project.pk)
                if actor.is_authenticated:
                    self.client.force_login(actor)
                    response = self.client.get(self.url)
                    self.assertEqual(response.status_code, 404)
                else:
                    self.client.logout()
                    response = self.client.get(self.url)
                    self.assertRedirects(response, f'{reverse("accounts:login")}?next={self.url}')
                for hidden in [self.project, task, incomplete, invalid]:
                    self.assertNotContains(response, hidden.title, status_code=response.status_code)
                self.assertNotContains(response, gettext("Invalid date ranges"), status_code=response.status_code)

    def test_missing_project_and_write_requests_are_rejected(self):
        self.assertEqual(self.client.get(reverse("projects:gantt", args=[self.project.pk + 1])).status_code, 404)
        self.assertEqual(self.client.head(self.url).status_code, 200)
        self.assertEqual(self.client.post(self.url, {"title": "Unexpected task"}).status_code, 405)
        self.assertFalse(self.project.tasks.exists())

    def test_overlapping_bars_follow_the_same_day_scale_across_nowruz(self):
        last = self.project.tasks.create(
            title="Release", start_date=date(2026, 3, 23), due_date=date(2026, 3, 23),
        )
        overlap = self.project.tasks.create(
            title="Review", start_date=date(2026, 3, 20), due_date=date(2026, 3, 22),
        )
        first = self.project.tasks.create(
            title="Build", start_date=date(2026, 3, 19), due_date=date(2026, 3, 21),
        )
        response = self.client.get(self.url)
        self.assertContains(response, 'style="--days: 5"')
        self.assertContains(response, digits.en_to_fa("1404/12/29"))
        self.assertContains(response, digits.en_to_fa("1405/01/01"))
        self.assertNotContains(response, "2026-03-")
        self.assertContains(response, 'class="gantt-bar"', count=3)
        html = response.content.decode()
        ruler, *rows = html.split('<li class="gantt-row"')
        self.assertEqual(len(rows), 3)
        dates = ["1404/12/28", "1404/12/29", "1405/01/01", "1405/01/02", "1405/01/03"]
        for offset, label in enumerate(dates):
            mark = f'<span style="--offset: {offset}"><bdi dir="ltr">{digits.en_to_fa(label)}</bdi></span>'
            self.assertIn(mark, ruler)
            ruler = ruler.partition(mark)[2]
        for row, (task, offset, duration) in zip(rows, [(first, 0, 3), (overlap, 1, 3), (last, 4, 1)]):
            with self.subTest(task=task):
                self.assertIn(f'data-task-id="{task.pk}"', row)
                self.assertIn(task.title, row)
                self.assertIn(f'style="--offset: {offset}; --duration: {duration}"', row)

    def test_multi_month_chart_keeps_full_titles_and_days_between_tasks(self):
        title = "A" * 200
        self.project.tasks.create(title=title, start_date=date(2026, 3, 19), due_date=date(2026, 6, 22))
        self.project.tasks.create(
            title="Month boundary", start_date=date(2026, 4, 20), due_date=date(2026, 4, 21),
        )
        self.project.tasks.create(title="Last day", start_date=date(2026, 6, 22), due_date=date(2026, 6, 22))

        response = self.client.get(self.url)
        self.assertContains(response, title)
        self.assertContains(response, 'style="--days: 96"')
        self.assertContains(response, 'style="--offset: 0; --duration: 96"')
        self.assertContains(response, 'style="--offset: 32; --duration: 2"')
        self.assertContains(response, 'style="--offset: 95; --duration: 1"')
        self.assertContains(response, digits.en_to_fa("1405/01/31"))
        self.assertContains(response, digits.en_to_fa("1405/02/01"))
        self.assertContains(response, digits.en_to_fa("1405/04/01"))
        self.assertContains(response, 'role="region" tabindex="0" aria-labelledby="gantt-heading"')
        self.assertContains(response, f'<h2 id="gantt-heading">{gettext("Gantt chart")}</h2>', html=True)

    def test_sparse_ruler_preserves_the_exact_last_day_of_a_long_schedule(self):
        first = date(2024, 1, 1)
        last = date(2025, 12, 30)
        self.project.tasks.create(title="Start", start_date=first, due_date=first)
        self.project.tasks.create(title="Finish", start_date=last, due_date=last)

        response = self.client.get(self.url)
        self.assertContains(response, 'style="--days: 730"')
        self.assertContains(response, 'style="--offset: 729; --duration: 1"')
        for offset, label in [(0, "1402/10/11"), (729, "1404/10/09")]:
            self.assertContains(
                response, f'<span style="--offset: {offset}"><bdi dir="ltr">{digits.en_to_fa(label)}</bdi></span>',
                count=1, html=True,
            )
        self.assertContains(response, 'class="gantt-bar"', count=2)
        self.assertLessEqual(len(response.context["gantt_ticks"]), 366)

    def test_ruler_and_text_dates_match_edit_form_across_a_jalali_leap_day(self):
        task = self.project.tasks.create(title="Year end")
        edit_url = reverse("projects:edit_task", args=[self.project.pk, task.pk])
        response = self.client.post(edit_url, {
            "title": task.title, "start_date": digits.en_to_fa("1403/12/30"), "due_date": "1404/1/1",
        })
        self.assertRedirects(response, self.board_url)
        form = self.client.get(edit_url).context["form"]
        response = self.client.get(self.url)
        html = response.content.decode()
        ruler = html.split('<div class="gantt-ruler">', 1)[1].split('</div>', 1)[0]
        dates = html.split('<dl class="task-dates">', 1)[1].split('</dl>', 1)[0]
        for field, expected in [("start_date", "1403/12/30"), ("due_date", "1404/01/01")]:
            label = form[field].value()
            self.assertEqual(label, digits.en_to_fa(expected))
            self.assertInHTML(f'<bdi dir="ltr">{label}</bdi>', ruler, count=1)
            self.assertInHTML(f'<bdi dir="ltr">{label}</bdi>', dates, count=1)
        self.assertContains(response, f'{gettext("Duration (days)")}: {digits.en_to_fa("2")}')
        self.assertNotContains(response, "2025-03-")

    def test_text_list_has_one_readable_row_per_task_with_status_and_escaped_titles(self):
        self.project.title = "<em>Schedule & dates</em>"
        self.project.save(update_fields=["title"])
        day = date(2026, 3, 21)
        tasks = [
            self.project.tasks.create(
                title=f'<script>"{status}"</script> & review', status=status, start_date=day, due_date=day,
            ) for status in Task.Status.values
        ]
        response = self.client.get(self.url)
        self.assertNotContains(response, self.project.title)
        self.assertContains(response, escape(self.project.title))
        self.assertContains(
            response, '<input type="checkbox" id="gantt-list-mode" aria-controls="gantt-schedule">', html=True,
        )
        self.assertContains(
            response, f'<label for="gantt-list-mode">{gettext("Show as a text list")}</label>', html=True,
        )
        self.assertContains(response, 'id="gantt-schedule"', count=1)
        self.assertContains(response, f'<ol class="gantt-rows" role="list" aria-label="{gettext("Scheduled tasks")}">')
        rows = response.content.decode().split('<li class="gantt-row"')[1:]
        self.assertEqual(len(rows), len(tasks))
        for task, row in zip(tasks, rows):
            with self.subTest(status=task.status):
                self.assertNotContains(response, task.title)
                self.assertContains(response, escape(task.title), count=1)
                text, track = row.split('<div class="gantt-track" aria-hidden="true">')
                self.assertIn(escape(task.title), text)
                self.assertIn(gettext("Status"), text)
                self.assertIn(task.get_status_display(), text)
                self.assertIn(gettext("Start date"), text)
                self.assertIn(gettext("Due date"), text)
                self.assertIn(f'{gettext("Duration (days)")}: {digits.en_to_fa("1")}', text)
                self.assertIn('class="gantt-bar"', track)

    def test_unsupported_dates_are_reported_without_distorting_other_rows(self):
        for day in (date.min, date.max):
            self.project.tasks.create(title=f"<em>Outside {day.year}</em>", start_date=day, due_date=day)
        response = self.client.get(self.url)
        self.assertContains(response, gettext("No tasks have a valid date range to display."))
        self.assertContains(response, gettext("Invalid date ranges"))
        self.assertNotEqual(gettext("Invalid date ranges"), "Invalid date ranges")
        self.assertNotContains(response, 'class="gantt-chart"')
        self.assertNotContains(response, gettext("This project has no tasks yet."))
        self.assertNotContains(response, gettext("Tasks without a complete date range"))

        day = date(2026, 3, 21)
        self.project.tasks.create(title="Valid", start_date=day, due_date=day)
        self.project.tasks.create(title="Unscheduled")
        response = self.client.get(self.url)
        self.assertEqual(response.context["time_range"], {"start_date": day, "end_date": day, "day_count": 1})
        self.assertContains(response, 'class="gantt-bar"', count=1)
        self.assertContains(response, gettext("Tasks without a complete date range"))
        self.assertContains(response, "Unscheduled")
        self.assertContains(response, 'class="message error"')
        for invalid_date in (date.min, date.max):
            self.assertContains(response, f"&lt;em&gt;Outside {invalid_date.year}&lt;/em&gt;")
            self.assertNotContains(response, invalid_date.isoformat())


class GanttPrintTests(GanttTestCase):
    def test_empty_print_layout_is_linked_and_has_no_artificial_range(self):
        schedule = self.client.get(self.url)
        self.assertContains(schedule, f'href="{self.print_url}"')
        self.assertNotEqual(gettext("Print layout"), "Print layout")
        self.assertContains(schedule, gettext("Print layout"))
        response = self.client.get(self.print_url)
        self.assertContains(response, f'href="{self.url}"')
        self.assertContains(response, self.project.title)
        self.assertContains(response, gettext("This project has no tasks yet."))
        self.assertNotContains(response, gettext("Schedule range"))
        self.assertNotContains(response, "<table")

    def test_incomplete_and_invalid_tasks_are_listed_once_outside_the_chart(self):
        missing = [
            self.project.tasks.create(title="No dates"),
            self.project.tasks.create(title="Only start", start_date=date(2025, 1, 1)),
            self.project.tasks.create(title="Only due", due_date=date(2027, 1, 1)),
        ]
        response = self.client.get(self.print_url)
        self.assertContains(response, gettext("No tasks have a complete date range to display."))
        self.assertNotContains(response, "<table")
        invalid = self.project.tasks.create(
            title="<b>Unsupported</b>", start_date=date.min, due_date=date.max, status=Task.Status.DONE,
        )
        response = self.client.get(self.print_url)
        self.assertContains(response, gettext("No tasks have a valid date range to display."))
        self.assertNotContains(response, "<table")

        self.project.tasks.create(title="Scheduled", start_date=date(2026, 3, 21), due_date=date(2026, 4, 21))
        response = self.client.get(self.print_url)
        self.assertContains(response, 'class="track"', count=3)
        self.assertNotContains(response, date.min.isoformat())
        self.assertNotContains(response, invalid.title)
        chart, invalid_list = response.content.decode().split(f'<h2>{gettext("Invalid date ranges")}</h2>')
        invalid_list, incomplete = invalid_list.split(f'<h2>{gettext("Tasks without a complete date range")}</h2>')
        self.assertIn(escape(invalid.title), invalid_list)
        self.assertIn(invalid.get_status_display(), invalid_list)
        self.assertNotIn(escape(invalid.title), chart)
        for task in missing:
            self.assertNotIn(task.title, chart)
            self.assertEqual(incomplete.count(task.title), 1)
        self.assertEqual(incomplete.count(Task.Status.TODO.label), 3)

    def test_one_day_print_has_a_jalali_column_and_a_text_legend_for_every_status(self):
        day = date(2025, 3, 20)
        for status in Task.Status.values:
            self.project.tasks.create(title=f"Review {status}", status=status, start_date=day, due_date=day)
        response = self.client.get(self.print_url)
        self.assertContains(response, '<html lang="fa" dir="rtl">')
        self.assertContains(response, 'class="day"', count=1)
        self.assertContains(response, f'aria-label="{digits.en_to_fa("1403/12/30")}"')
        self.assertNotContains(response, day.isoformat())
        self.assertContains(response, 'class="track" colspan="1"', count=3)
        self.assertNotEqual(gettext("Status key"), "Status key")
        header, rows = response.content.decode().split("<tbody>")
        self.assertIn(gettext("Status key"), header)
        for status, label in Task.Status.choices:
            self.assertIn(label, header)
            self.assertIn(f'data-status="{status}"', header)
            self.assertIn(label, rows)
        self.assertEqual(rows.count(f'{gettext("Duration (days)")}: {digits.en_to_fa("1")}'), 3)

    def test_overlaps_and_boundary_days_keep_their_exact_print_columns_across_nowruz(self):
        first = date(2026, 3, 7)
        new_year = date(2026, 3, 21)
        last_day = date(2026, 3, 20)
        self.project.tasks.create(title="New year", start_date=new_year, due_date=new_year)
        self.project.tasks.create(title="Year end", start_date=last_day, due_date=last_day)
        self.project.tasks.create(title="Bridge", start_date=last_day, due_date=date(2026, 3, 22))
        self.project.tasks.create(title="Whole range", start_date=first, due_date=date(2026, 3, 24))

        response = self.client.get(self.print_url)
        first_table, second_table = response.content.decode().split("<table>")[1:]
        self.assertIn(f'aria-label="{digits.en_to_fa("1404/12/29")}"', first_table)
        self.assertIn(f'aria-label="{digits.en_to_fa("1405/01/01")}"', second_table)
        self.assertNotContains(response, "2026-03-")
        for table, expected in [
            (first_table, [("Whole range", 0, 14), ("Year end", 13, 1), ("Bridge", 13, 1)]),
            (second_table, [("Whole range", 0, 4), ("Bridge", 0, 2), ("New year", 0, 1)]),
        ]:
            rows = table.split("<tbody>")[1].split('<th scope="row">')[1:]
            self.assertEqual(len(rows), len(expected))
            for row, (title, offset, width) in zip(rows, expected):
                before, bar = row.split('<td class="track"')
                self.assertIn(title, before)
                self.assertEqual(before.count("<td>"), offset)
                self.assertIn(f'colspan="{width}"', bar.split(">", 1)[0])
            self.assertIn(f'{gettext("Duration (days)")}: {digits.en_to_fa("18")}', rows[0])

    def test_long_mixed_titles_and_dense_rows_survive_a_multi_month_schedule(self):
        self.project.title = "<em>Launch & planning</em>"
        self.project.save(update_fields=["title"])
        title = (gettext("Task title") + " <script>release</script> ").ljust(200, "W")
        start = date(2026, 3, 19)
        end = date(2026, 6, 22)
        self.project.tasks.create(title=title, start_date=start, due_date=end)
        Task.objects.bulk_create([
            Task(project=self.project, title=f"Milestone {index:02}", start_date=start, due_date=start)
            for index in range(40)
        ])
        response = self.client.get(self.print_url)
        self.assertNotContains(response, self.project.title)
        self.assertNotContains(response, title)
        self.assertContains(response, f"<bdi>{escape(self.project.title)}</bdi>")
        self.assertContains(response, f"<bdi>{escape(title)}</bdi>", count=7)
        self.assertContains(response, 'class="day"', count=96)
        self.assertContains(response, '<th scope="row">', count=47)
        self.assertContains(response, 'class="track" colspan="14"', count=6)
        self.assertContains(response, 'class="track" colspan="12"', count=1)
        self.assertContains(response, f'aria-label="{digits.en_to_fa("1405/04/01")}"')
        self.assertContains(response, f'{gettext("Duration (days)")}: {digits.en_to_fa("96")}', count=7)

    @patch("projects.gantt.PERIODS_PER_DOCUMENT", 2)
    def test_document_boundary_keeps_empty_days_and_the_final_one_day_task(self):
        first = date(2026, 3, 21)
        last = date(2026, 4, 18)
        self.project.tasks.create(title="Opening", start_date=first, due_date=first)
        self.project.tasks.create(title="Closing", start_date=last, due_date=last)
        response = self.client.get(self.print_url)
        self.assertContains(response, 'href="?part=2"')
        self.assertContains(response, gettext("No tasks are scheduled in this period."), count=1)
        self.assertContains(response, 'class="day"', count=28)
        self.assertContains(response, "Opening")
        self.assertNotContains(response, "Closing")
        response = self.client.get(self.print_url, {"part": 2})
        self.assertContains(response, 'href="?part=1"')
        self.assertContains(response, 'class="day"', count=1)
        self.assertContains(response, f'aria-label="{digits.en_to_fa("1405/01/29")}"')
        self.assertContains(response, "Closing")
        self.assertNotContains(response, "Opening")

    def test_owner_and_member_can_print_only_the_selected_project(self):
        local = self.project.tasks.create(title="Local task", start_date=date(2026, 1, 1), due_date=date(2026, 1, 1))
        shared = Project.objects.create(title="Shared elsewhere", owner=self.member)
        ProjectMember.objects.create(project=shared, user=self.owner)
        private = Project.objects.create(title="Private elsewhere", owner=self.outsider)
        for project in [shared, private]:
            project.tasks.create(title="Unrelated task", start_date=date(2026, 1, 1), due_date=date(2026, 1, 1))
            project.tasks.create(title="Unrelated incomplete")
        for actor in [self.owner, self.member]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                response = self.client.get(self.print_url, {"project_id": shared.pk})
                self.assertContains(response, local.title)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertNotContains(response, "Unrelated")
                self.assertNotContains(response, "elsewhere")
                self.assertNotContains(response, actor.username)
        self.assertEqual(self.client.head(self.print_url).status_code, 200)
        self.assertEqual(self.client.post(self.print_url).status_code, 405)

    def test_guest_nonmember_and_removed_member_cannot_print_project_data(self):
        task = self.project.tasks.create(title="Confidential", assignee=self.outsider)
        self.client.logout()
        response = self.client.get(self.print_url)
        self.assertRedirects(response, f'{reverse("accounts:login")}?next={self.print_url}')
        self.assertNotContains(response, task.title, status_code=302)
        self.membership.delete()
        for actor in [self.member, self.outsider]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                response = self.client.get(self.print_url, {"part": 2})
                self.assertNotContains(response, self.project.title, status_code=404)
                self.assertNotContains(response, task.title, status_code=404)
        missing = reverse("projects:gantt_print", args=[self.project.pk + 1])
        self.assertEqual(self.client.get(missing).status_code, 404)


class GanttPDFTests(GanttTestCase):
    def setUp(self):
        super().setUp()
        self.pdf_url = reverse("projects:gantt_pdf", args=[self.project.pk])

    def read_pdf(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        with pdfium.PdfDocument(response.content) as document:
            self.assertIn(self.project.title, document.get_metadata_value("Title"))
            return [page.get_textpage().get_text_bounded() for page in document]

    def test_chart_and_print_layout_link_to_a_real_multipage_pdf(self):
        old_title = self.project.title
        title = 'RenamedLaunch / "Demo" & ' + gettext("Project tasks")
        self.client.force_login(self.owner)
        response = self.client.post(reverse("projects:edit", args=[self.project.pk]), {"title": title})
        self.assertRedirects(response, self.board_url)
        self.project.refresh_from_db()
        self.assertEqual(self.project.title, title)
        self.client.force_login(self.member)
        start = date(2026, 3, 19)
        self.project.tasks.create(
            title=gettext("Task title") + " / API v2", start_date=start, due_date=date(2026, 6, 22),
        )
        Task.objects.bulk_create([
            Task(project=self.project, title=f"Check {i}", start_date=start, due_date=start)
            for i in range(18)
        ])
        for url in [self.url, self.print_url]:
            page = self.client.get(url)
            self.assertContains(page, f'href="{self.pdf_url}"')
            self.assertContains(page, gettext("Download PDF"))
        self.assertNotEqual(gettext("Download PDF"), "Download PDF")

        response = self.client.get(self.pdf_url)
        pages = self.read_pdf(response)
        self.assertGreater(len(pages), 1)
        self.assertIn("RenamedLaunch", pages[0])
        self.assertNotIn(old_title, "\n".join(pages))
        self.assertIn(digits.en_to_fa("1404/12/28"), pages[0])
        self.assertIn(digits.en_to_fa("1405/04/01"), pages[-1])
        self.assertEqual(response["Content-Disposition"], f'attachment; filename="gantt-{self.project.pk}.pdf"')
        self.assertIn("no-store", response["Cache-Control"])
        pdf = response.content
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertTrue(pdf.rstrip().endswith(b"%%EOF"))
        # Chromium embeds variable font glyphs as Type 3 drawing programs.
        families = re.findall(rb"/FontFamily\s*\(([^)]+)\)", pdf)
        self.assertEqual(set(families), {b"DAMOON VF"})
        self.assertIn(b"/FontWeight 400", pdf)
        self.assertIn(b"/FontWeight 700", pdf)
        self.assertIn(b"/CharProcs", pdf)
        self.assertIn(b"/ToUnicode", pdf)

    @patch("projects.gantt.PERIODS_PER_DOCUMENT", 1)
    def test_long_schedule_download_uses_the_selected_print_document(self):
        self.project.tasks.create(title="Long task", start_date=date(2026, 3, 7), due_date=date(2026, 3, 21))
        self.project.tasks.create(title="FirstOnly", start_date=date(2026, 3, 7), due_date=date(2026, 3, 7))
        self.project.tasks.create(title="SecondOnly", start_date=date(2026, 3, 21), due_date=date(2026, 3, 21))
        self.assertNotContains(self.client.get(self.url), f'href="{self.pdf_url}"')
        page = self.client.get(self.print_url, {"part": 2})
        self.assertContains(page, f'href="{self.pdf_url}?part=2"')
        self.assertContains(page, gettext("Download this document as PDF"))
        response = self.client.get(self.pdf_url, {"part": 2})
        self.assertEqual(response["Content-Disposition"], f'attachment; filename="gantt-{self.project.pk}-part-2.pdf"')
        text = "\n".join(self.read_pdf(response))
        self.assertIn("SecondOnly", text)
        self.assertNotIn("FirstOnly", text)
        self.assertEqual(response.context["periods"], page.context["periods"])
        self.assertEqual(response.context["part"].number, 2)

    def test_empty_pdf_has_a_project_heading_and_no_timeline(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.pdf_url)
        page, = self.read_pdf(response)
        self.assertIn(self.project.title, page)
        self.assertNotRegex(page, r"\d{4}/\d{2}/\d{2}")
        self.assertEqual(response.context["periods"], [])
        self.assertContains(self.client.get(self.print_url), gettext("This project has no tasks yet."))

    def test_pdf_rows_match_visible_gantt_order_and_jalali_dates(self):
        last_day = date(2026, 3, 20)
        new_year = date(2026, 3, 21)
        self.project.tasks.create(title="RowRelease", start_date=new_year, due_date=new_year)
        task = self.project.tasks.create(
            title="RowReview", description="DescriptionOutsideSchedule",
            start_date=last_day, due_date=new_year, status=Task.Status.IN_PROGRESS,
        )
        self.project.tasks.create(title="RowBuild", start_date=last_day, due_date=last_day, status=Task.Status.DONE)
        self.project.tasks.create(title="RowPending", start_date=last_day)
        self.project.tasks.create(title="RowInvalid", start_date=date.min, due_date=date.min)
        task.comments.create(author=self.owner, body="CommentOutsideSchedule")
        shared = Project.objects.create(title="OtherShared", owner=self.member)
        ProjectMember.objects.create(project=shared, user=self.owner)
        private = Project.objects.create(title="OtherPrivate", owner=self.outsider)
        for other in [shared, private]:
            other.tasks.create(title="OtherScheduled", start_date=last_day, due_date=new_year)
            other.tasks.create(title="OtherInvalid", start_date=date.max, due_date=date.max)
            other.tasks.create(title="OtherPending")

        for actor in [self.owner, self.member]:
            with self.subTest(actor=actor):
                self.client.force_login(actor)
                gantt = self.client.get(self.url)
                response = self.client.get(self.pdf_url, {"project_id": shared.pk})
                text = "\n".join(self.read_pdf(response))
                self.assertNotIn("Other", text)
                self.assertNotIn("CommentOutsideSchedule", text)
                self.assertNotIn(task.description, text)
                self.assertNotIn("2026-03", text)
                # Single-word markers stay stable across bidirectional PDF text extractors.
                titles = re.findall(r"Row[A-Za-z]+", text)
                self.assertEqual(titles, re.findall(r"Row[A-Za-z]+", gantt.content.decode()))
                self.assertEqual(titles, ["RowBuild", "RowReview", "RowRelease", "RowInvalid", "RowPending"])
                expected_dates = {
                    row["title"]: [format_jalali_date(row["start_date"]), format_jalali_date(row["due_date"])]
                    for row in gantt.context["scheduled_tasks"]
                }
                details = re.split(r"Row[A-Za-z]+", text)[1:]
                for title, body in zip(titles, details, strict=True):
                    dates = re.findall(r"\d{4}/\d{2}/\d{2}", body)
                    self.assertEqual(dates, expected_dates.get(title, []), title)

    @patch("projects.views.render_gantt_pdf")
    def test_only_safe_requests_for_visible_projects_reach_the_renderer(self, renderer):
        self.project.tasks.create(title="MembersOnly", assignee=self.outsider)
        self.assertEqual(self.client.post(self.pdf_url).status_code, 405)
        missing = reverse("projects:gantt_pdf", args=[self.project.pk + 1])
        self.assertEqual(self.client.get(missing).status_code, 404)
        self.membership.delete()
        for actor in [self.member, self.outsider]:
            self.client.force_login(actor)
            for method in [self.client.get, self.client.head]:
                with self.subTest(actor=actor, method=method.__name__):
                    response = method(self.pdf_url, {"part": 2})
                    self.assertNotContains(response, self.project.title, status_code=404)
                    self.assertNotContains(response, "MembersOnly", status_code=404)
                    self.assertNotIn("Content-Disposition", response)
        self.client.logout()
        self.assertRedirects(self.client.get(self.pdf_url), f'{reverse("accounts:login")}?next={self.pdf_url}')
        renderer.assert_not_called()

    def test_removed_member_does_not_receive_a_download_already_in_progress(self):
        def revoke_membership(context):
            self.membership.delete()
            return b"%PDF-1.4\nPrivateSchedule\n%%EOF"

        with patch("projects.views.render_gantt_pdf", side_effect=revoke_membership) as renderer:
            response = self.client.get(self.pdf_url)
        renderer.assert_called_once()
        self.assertNotContains(response, "PrivateSchedule", status_code=404)
        self.assertNotIn("Content-Disposition", response)

    @patch("projects.gantt.PERIODS_PER_DOCUMENT", 1)
    def test_renderer_error_or_truncated_file_returns_localized_recovery_for_the_same_document(self):
        self.project.tasks.create(title="PrivateSchedule", start_date=date(2026, 3, 7), due_date=date(2026, 3, 21))
        heading = gettext("Could not create the Gantt PDF")
        self.assertNotEqual(heading, "Could not create the Gantt PDF")
        for failure in [RuntimeError("InternalRendererDetails"), b"%PDF-1.4\nInternalRendererDetails"]:
            with self.subTest(failure=failure), patch("projects.views.render_gantt_pdf", side_effect=[failure]):
                with self.assertLogs("projects.views", level="ERROR"):
                    response = self.client.get(self.pdf_url, {"part": 2})
                self.assertContains(response, f"<h1>{heading}</h1>", status_code=503, html=True)
                self.assertContains(response, f'href="{self.print_url}?part=2"', status_code=503)
                self.assertContains(response, f'href="{self.url}"', status_code=503)
                self.assertNotContains(response, "InternalRendererDetails", status_code=503)
                self.assertNotContains(response, "PrivateSchedule", status_code=503)
                self.assertNotIn("Content-Disposition", response)
                self.assertIn("no-store", response["Cache-Control"])

    def test_missing_local_resources_fail_without_disclosing_paths(self):
        with TemporaryDirectory() as folder, self.settings(BASE_DIR=Path(folder), DEBUG=True):
            with self.assertLogs("projects.views", level="ERROR"), self.assertLogs("django.request", level="ERROR"):
                response = self.client.get(self.pdf_url)
        self.assertNotContains(response, folder, status_code=503)
        self.assertNotContains(response, "FileNotFoundError", status_code=503)
        self.assertNotContains(response, "gantt-print.css", status_code=503)
        self.assertContains(response, gettext("Could not create the Gantt PDF"), status_code=503)
