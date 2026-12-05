from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

from django.contrib.auth.models import User
from django.db import connection, transaction
from django.db.models import Max, Q
from django.test import TestCase, TransactionTestCase

from citation import models


class TestModelManagers(TestCase):
    @classmethod
    def setUpClass(cls):
        super(TestModelManagers, cls).setUpClass()
        cls.user = User.objects.create_user(
            username="foo", email="a@b.com", password="bar"
        )
        cls.second_user = User.objects.create_user(
            username="bar", email="bar@b.com", password="bar"
        )
        cls.author_detached = {
            "orcid": "1234",
            "type": "foo",
            "given_name": "Bob",
            "family_name": "Smith",
        }
        cls.context = models.AuditCommand.objects.create(
            creator=cls.user, action=models.AuditCommand.Action.MANUAL
        )
        cls.second_context = models.AuditCommand.objects.create(
            creator=cls.second_user, action=models.AuditCommand.Action.MANUAL
        )
        cls.container = models.Container.objects.create(name="Test Container")
        cls.publication = models.Publication.objects.create(
            title="Test Publication",
            added_by=cls.user,
            container=cls.container,
        )

    @staticmethod
    def to_dict(instance):
        return {
            field.column: getattr(instance, field.column)
            for field in instance._meta.local_fields
        }

    def check_auditlog(self, user, action, instance, auditlog):
        payload = TestModelManagers.to_dict(instance)
        table = instance._meta.db_table
        self.assertEqual(auditlog.user_id, user.id)
        self.assertEqual(auditlog.table, table)
        self.assertEqual(auditlog.action, action)
        self.assertEqual(auditlog.payload, payload)

    def test_author_log_create(self):
        author = models.Author.objects.log_create(
            audit_command=self.context, **self.author_detached
        )
        auditlog = models.AuditLog.objects.first()
        self.assertEqual(auditlog.table, "author")
        self.assertEqual(auditlog.action, "INSERT")
        self.assertEqual(auditlog.row_id, author.id)

    def test_author_log_get_or_create(self):
        author, created = models.Author.objects.log_get_or_create(
            audit_command=self.context, **self.author_detached
        )
        auditlog = models.AuditLog.objects.first()
        self.assertEqual(auditlog.table, "author")
        self.assertEqual(auditlog.action, "INSERT")
        self.assertEqual(auditlog.row_id, author.id)

        author2, created = models.Author.objects.log_get_or_create(
            audit_command=self.context, id=author.id, **self.author_detached
        )
        auditlog2 = models.AuditLog.objects.filter(action="UPDATE").first()
        self.assertEqual(auditlog2, None)

    def test_author_log_update(self):
        models.Author.objects.create(**self.author_detached)
        models.Author.objects.log_update(audit_command=self.context, given_name="Ralph")
        auditlog = models.AuditLog.objects.first()
        self.assertEqual(auditlog.table, "author")
        self.assertEqual(auditlog.action, "UPDATE")
        self.assertEqual(auditlog.payload["data"]["given_name"]["new"], "Ralph")
        self.assertEqual(auditlog.payload["data"]["given_name"]["old"], "Bob")

    def test_batch_update_rejects_primary_key_changes(self):
        author = models.Author.objects.create(**self.author_detached)
        for field in ("id", "pk"):
            with (
                self.subTest(field=field),
                self.assertRaisesMessage(ValueError, "row identity"),
            ):
                models.Author.objects.filter(pk=author.pk).log_update(
                    self.context, **{field: author.pk + 1}
                )
        self.assertTrue(models.Author.objects.filter(pk=author.pk).exists())
        self.assertFalse(
            models.AuditLog.objects.filter(audit_command=self.context).exists()
        )

    def test_author_log_delete(self):
        models.Author.objects.create(**self.author_detached)
        models.Author.objects.all().log_delete(audit_command=self.context)
        auditlog = models.AuditLog.objects.first()
        self.assertEqual(auditlog.table, "author")
        self.assertEqual(auditlog.action, "DELETE")
        # auditlog.payload.pop('name')
        self.assertEqual(
            auditlog.payload["data"]["given_name"], self.author_detached["given_name"]
        )

    def test_audit_log_contribution(self):
        publication_id = self.publication.pk
        models.AuditLog.objects.create(
            row_id=publication_id, table="publication", audit_command=self.context
        )
        models.AuditLog.objects.create(
            row_id=publication_id,
            table="publication",
            audit_command=self.second_context,
        )

        cd = self.publication.contributor_data(latest=True)

        date_values = (
            models.AuditLog.objects.filter(
                Q(row_id=publication_id) & Q(audit_command__action="MANUAL")
            )
            .annotate(date_added=(Max("audit_command__date_added")))
            .values_list("date_added")
        )

        # verify the contribution value
        date_value = date_values.filter(audit_command__creator__username="bar")
        self.assertDictEqual(
            cd[0],
            {"creator": "bar", "contribution": 50, "date_added": date_value[0][0]},
        )

        date_value = date_values.filter(audit_command__creator__username="foo")
        self.assertDictEqual(
            cd[1],
            {"creator": "foo", "contribution": 50, "date_added": date_value[0][0]},
        )

        models.AuditLog.objects.create(
            row_id=publication_id,
            table="publication",
            audit_command=self.second_context,
        )

        cd = self.publication.contributor_data(latest=True)

        # verify the last date_added record is at top
        date_value = date_values.filter(audit_command__creator__username="bar")
        self.assertDictEqual(
            cd[0],
            {"creator": "bar", "contribution": 66, "date_added": date_value[0][0]},
        )


class ConcurrentAuditTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="curator")
        self.container = models.Container.objects.create(name="Journal")
        self.publication = self.create_publication()
        self.first = models.AuditCommand.objects.create(
            creator=self.user, action="MANUAL"
        )
        self.second = models.AuditCommand.objects.create(
            creator=self.user, action="MANUAL"
        )

    def create_publication(self):
        return models.Publication.objects.create(
            title="Initial",
            added_by=self.user,
            container=self.container,
            date_published_text="2018",
        )

    def check_competing_update(self, batch):
        publication = self.publication
        worker_pids = Queue()

        def update_from_other_connection():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout TO '10s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    worker_pids.put(cursor.fetchone()[0])
                target = (
                    models.Publication.objects.filter(pk=publication.pk)
                    if batch
                    else publication
                )
                target.log_update(self.second, title="Final")
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with transaction.atomic():
                # Keep the first edit uncommitted until the second writer is waiting for this row.
                models.Publication.objects.get(pk=publication.pk).log_update(
                    self.first, title="Intermediate", volume="42"
                )
                worker = executor.submit(update_from_other_connection)
                worker_pid = worker_pids.get(timeout=5)
                deadline = monotonic() + 5
                with connection.cursor() as cursor:
                    while True:
                        cursor.execute(
                            "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))",
                            [worker_pid],
                        )
                        if cursor.fetchone()[0]:
                            break
                        if worker.done():
                            worker.result()
                            self.fail(
                                "Worker finished before the first transaction committed"
                            )
                        self.assertLess(
                            monotonic(),
                            deadline,
                            "Worker did not block on the first writer",
                        )
                        sleep(0.01)
            worker.result(timeout=10)

        publication.refresh_from_db()
        self.assertEqual((publication.title, publication.volume), ("Final", "42"))
        self.assertEqual(
            models.AuditLog.objects.get(audit_command=self.second).payload["data"],
            {"title": {"old": "Intermediate", "new": "Final"}},
        )

    def test_instance_update_waits_and_preserves_other_fields(self):
        self.check_competing_update(batch=False)

    def test_batch_update_waits_and_logs_committed_old_values(self):
        self.check_competing_update(batch=True)

    def test_batch_membership_stays_fixed_until_write(self):
        def insert_matching_row():
            try:
                return self.create_publication().pk
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as executor:
            inserted = []

            def insert_before_update(execute, sql, params, many, context):
                if sql.startswith('UPDATE "citation_publication"') and not inserted:
                    inserted.append(
                        executor.submit(insert_matching_row).result(timeout=5)
                    )
                return execute(sql, params, many, context)

            with connection.execute_wrapper(insert_before_update):
                models.Publication.objects.filter(title="Initial").log_update(
                    self.second, title="Edited"
                )

        self.assertEqual(
            models.Publication.objects.get(pk=inserted[0]).title, "Initial"
        )
        self.assertEqual(
            models.AuditLog.objects.get(audit_command=self.second).row_id,
            self.publication.pk,
        )

    def test_audit_uses_stored_values_for_derived_fields_and_foreign_keys(self):
        for batch in (False, True):
            with self.subTest(batch=batch):
                pub = self.create_publication()
                target = models.Publication.objects.filter(pk=pub.pk) if batch else pub
                target.log_update(
                    self.second,
                    date_published_text="Jan 2024",
                    assigned_curator_id=str(self.user.pk),
                )
                pub.refresh_from_db()
                self.assertEqual(pub.year_published, 2024)
                self.assertEqual(
                    models.AuditLog.objects.get(row_id=pub.pk).payload["data"],
                    {
                        "assigned_curator": {"old": None, "new": self.user.pk},
                        "date_published_text": {"old": "2018", "new": "Jan 2024"},
                        "year_published": {"old": 2018, "new": 2024},
                    },
                )
