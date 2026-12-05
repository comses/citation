import json

from django.urls import reverse

from citation.models import AuditCommand, Note

from .test_views import PublicationDetailTest


class PublicationEndpointTest(PublicationDetailTest):
    def setUp(self):
        super().setUp()
        self.initial_audit_count = AuditCommand.objects.count()

    def test_publication_list_get_returns_paginated_json(self):
        self.login("bobsmith", "test")

        response = self.client.get(
            self._json_url("citation:publications"), HTTP_ACCEPT="application/json"
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("json", response.data)
        payload = json.loads(response.data["json"])
        self.assertEqual(payload["count"], 1)
        self.assertEqual(
            payload["results"][0]["detail_url"], self.publication.get_absolute_url()
        )

    def test_publication_list_post_returns_validation_errors(self):
        self.login("bobsmith", "test")

        response = self.client.post(
            self._json_url("citation:publications"),
            data={"title": "Incomplete publication"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("flagged", response.data)

    def _put_title(self, user, title):
        self.client.force_login(user)
        data = self._publication_payload()
        data["title"] = title
        return self.client.put(
            self._json_url("citation:publication_detail", self.publication.pk),
            data=json.dumps(data),
            content_type="application/json",
        )

    def test_assigned_curator_can_update_publication(self):
        self.publication.assigned_curator = self.user
        self.publication.save(update_fields=["assigned_curator"])

        response = self._put_title(self.user, "Updated through endpoint")

        self.assertEqual(response.status_code, 200)
        self.publication.refresh_from_db()
        self.assertEqual(self.publication.title, "Updated through endpoint")
        self.assertEqual(AuditCommand.objects.count(), self.initial_audit_count + 1)
        self.assertEqual(AuditCommand.objects.latest("pk").creator, self.user)

    def test_other_authenticated_user_cannot_edit_assigned_publication(self):
        self.publication.assigned_curator = self.create_user(username="assigned")
        self.publication.save(update_fields=["assigned_curator"])

        response = self._put_title(self.user, "Unauthorized update")

        self.assertEqual(response.status_code, 403)
        self.publication.refresh_from_db()
        self.assertEqual(self.publication.title, "Foo")
        self.assertEqual(AuditCommand.objects.count(), self.initial_audit_count)

    def test_unassigned_publication_cannot_be_edited_by_ordinary_staff(self):
        staff = self.create_user(username="staff", is_staff=True)

        response = self._put_title(staff, "Unauthorized update")

        self.assertEqual(response.status_code, 403)
        self.publication.refresh_from_db()
        self.assertEqual(self.publication.title, "Foo")
        self.assertEqual(AuditCommand.objects.count(), self.initial_audit_count)

    def test_administrator_can_edit_assigned_and_unassigned_publications(self):
        admin = self.create_user(username="admin", is_superuser=True, is_staff=True)
        for curator, title in ((self.user, "Assigned"), (None, "Unassigned")):
            with self.subTest(title=title):
                self.publication.assigned_curator = curator
                self.publication.save(update_fields=["assigned_curator"])

                response = self._put_title(admin, title)

                self.assertEqual(response.status_code, 200)
                self.publication.refresh_from_db()
                self.assertEqual(self.publication.title, title)
                self.assertEqual(AuditCommand.objects.latest("pk").creator, admin)

    def test_curator_publication_put_returns_validation_errors(self):
        self.publication.assigned_curator = self.user
        self.publication.save(update_fields=["assigned_curator"])
        self.login("bobsmith", "test")

        response = self.client.put(
            self._json_url("citation:publication_detail", self.publication.pk),
            data=json.dumps({"title": "Incomplete publication"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("flagged", response.data)

    def test_note_delete_soft_deletes_note(self):
        note = Note.objects.create(
            text="Needs review", added_by=self.user, publication=self.publication
        )
        self.login("bobsmith", "test")

        response = self.client.delete(reverse("citation:note_detail", args=[note.pk]))

        self.assertEqual(response.status_code, 204)
        note.refresh_from_db()
        self.assertEqual(note.deleted_by, self.user)
        self.assertIsNotNone(note.deleted_on)
        self.assertTrue(note.is_deleted)

    def _publication_payload(self):
        from citation.serializers import PublicationSerializer

        return PublicationSerializer(self.publication).data

    def _json_url(self, name, *args):
        return reverse(name, args=args)[:-1] + ".json/"
