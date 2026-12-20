from django.test import TestCase
from django.urls import reverse


class PublicPagesTests(TestCase):
    def test_about_page_names_project_author(self):
        response = self.client.get(reverse("pages:about"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "مونا زارعی")
        self.assertContains(response, "ژیار شیخی")

    def test_docs_and_home_pages_render(self):
        self.assertEqual(self.client.get(reverse("pages:docs")).status_code, 200)
        self.assertEqual(self.client.get(reverse("pages:home")).status_code, 200)
