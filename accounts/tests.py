from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse


class RegistrationTests(TestCase):
    def test_registration_signs_user_in(self):
        response = self.client.post(
            reverse("accounts:register"),
            {
                "username": "mona",
                "email": "mona@example.com",
                "password1": "Safe-example-pass-381!",
                "password2": "Safe-example-pass-381!",
            },
        )

        self.assertRedirects(response, reverse("dashboard:index"))
        self.assertTrue(User.objects.filter(username="mona").exists())
