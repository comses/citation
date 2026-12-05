from io import BytesIO
import socket
from unittest.mock import call, patch

import requests
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from urllib3.response import HTTPResponse

from citation import models
from citation.url_validation import fetch_public_url_headers


class ValidateUrlsCommandTest(TestCase):
    @patch("citation.signals.publications_changed.send_robust")
    @patch("citation.models.fetch_public_url_headers")
    def test_connection_failure_does_not_abort_remaining_urls(self, get, send_robust):
        user = models.User.objects.create_user(username="url-checker")
        container = models.Container.objects.create(name="Journal")
        publication = models.Publication.objects.create(
            title="URL validation publication",
            added_by=user,
            container=container,
        )
        category = models.CodeArchiveUrlCategory.objects.get(category="Unknown")
        unreachable = models.CodeArchiveUrl.objects.create(
            publication=publication,
            category=category,
            status=models.CodeArchiveUrl.STATUS.available,
            creator=user,
            url="https://unreachable.example/",
        )
        available = models.CodeArchiveUrl.objects.create(
            publication=publication,
            category=category,
            status=models.CodeArchiveUrl.STATUS.unavailable,
            creator=user,
            url="https://available.example/",
        )
        successful_response = requests.Response()
        successful_response.status_code = 200
        successful_response.reason = "OK"
        get.side_effect = [
            requests.ConnectionError("DNS failure"),
            successful_response,
        ]

        with self.captureOnCommitCallbacks(execute=True):
            call_command("validate_urls")

        unreachable.refresh_from_db()
        available.refresh_from_db()
        self.assertEqual(unreachable.status, models.CodeArchiveUrl.STATUS.unavailable)
        self.assertEqual(available.status, models.CodeArchiveUrl.STATUS.available)
        failed_log = models.URLStatusLog.objects.get(url=unreachable.url)
        self.assertEqual(failed_log.status_code, 0)
        self.assertEqual(failed_log.status_reason, "DNS failure")
        self.assertTrue(models.URLStatusLog.objects.filter(url=available.url).exists())
        self.assertEqual(
            send_robust.call_args_list,
            [
                call(
                    sender=models.CodeArchiveUrl,
                    publication_ids=(publication.pk,),
                    related_ids=(),
                ),
                call(
                    sender=models.CodeArchiveUrl,
                    publication_ids=(publication.pk,),
                    related_ids=(),
                ),
            ],
        )


def dns_answer(address):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 0))


class UnreadBody(BytesIO):
    def read(self, *args):
        raise AssertionError("The status checker must not read the response body")


class PublicUrlTransportTests(SimpleTestCase):
    def setUp(self):
        self.resolve = self.enterContext(
            patch("citation.url_validation.socket.getaddrinfo")
        )
        self.transport = self.enterContext(
            patch("urllib3.connectionpool.HTTPConnectionPool.urlopen", autospec=True)
        )

    def test_public_redirects_use_pinned_addresses_and_close_unread_responses(self):
        self.resolve.side_effect = [
            [dns_answer("8.8.8.8")],
            [dns_answer("1.1.1.1")],
            [dns_answer("2606:4700:4700::1111")],
        ]
        bodies = [UnreadBody() for _ in range(3)]
        self.transport.side_effect = [
            HTTPResponse(
                status=301,
                headers={"Location": "/new"},
                body=bodies[0],
                preload_content=False,
            ),
            HTTPResponse(
                status=302,
                headers={"Location": "https://archive.example:8443/code"},
                body=bodies[1],
                preload_content=False,
            ),
            HTTPResponse(
                status=403, reason="Forbidden", body=bodies[2], preload_content=False
            ),
        ]

        response = fetch_public_url_headers("http://catalog.example/old")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.reason, "Forbidden")
        self.assertTrue(all(body.closed for body in bodies))
        calls = self.transport.call_args_list
        self.assertEqual(
            [c.args[0].host for c in calls],
            ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"],
        )
        self.assertEqual([c.kwargs["url"] for c in calls], ["/old", "/new", "/code"])
        self.assertEqual(
            [c.kwargs["headers"]["Host"] for c in calls],
            ["catalog.example", "catalog.example", "archive.example:8443"],
        )
        tls = calls[-1].args[0]
        self.assertEqual(tls.port, 8443)
        self.assertEqual(tls.conn_kw["server_hostname"], "archive.example")
        self.assertEqual(tls.assert_hostname, "archive.example")
        self.assertEqual(tls.cert_reqs, "CERT_REQUIRED")

    def test_non_public_and_mixed_answers_are_rejected_before_transport(self):
        for address in ("127.0.0.1", "10.0.0.1", "169.254.1.1", "::1", "ff02::1"):
            with self.subTest(address=address):
                self.resolve.return_value = [dns_answer("1.1.1.1"), dns_answer(address)]
                with self.assertRaises(requests.exceptions.InvalidURL):
                    fetch_public_url_headers("https://archive.example/")
        self.transport.assert_not_called()

    def test_redirect_destination_is_checked_before_second_request(self):
        self.resolve.side_effect = [[dns_answer("8.8.8.8")], [dns_answer("::1")]]
        self.transport.return_value = HTTPResponse(
            status=307,
            headers={"Location": "https://other.example/"},
            preload_content=False,
        )
        with self.assertRaises(requests.exceptions.InvalidURL):
            fetch_public_url_headers("https://archive.example/")
        self.transport.assert_called_once()

    def test_scheme_and_credentials_are_rejected_before_resolution(self):
        for url in ("ftp://archive.example/code", "https://user@archive.example/code"):
            with (
                self.subTest(url=url),
                self.assertRaises(requests.exceptions.InvalidURL),
            ):
                fetch_public_url_headers(url)
        self.resolve.assert_not_called()
        self.transport.assert_not_called()

    def test_redirect_loop_is_bounded(self):
        self.resolve.return_value = [dns_answer("1.1.1.1")]
        self.transport.side_effect = lambda *args, **kwargs: HTTPResponse(
            status=302, headers={"Location": "/"}, preload_content=False
        )
        with self.assertRaises(requests.TooManyRedirects):
            fetch_public_url_headers("https://archive.example/")
        self.assertEqual(self.transport.call_count, 6)


class ZoteroUrlTests(TestCase):
    @patch(
        "requests.sessions.Session.send",
        side_effect=AssertionError("unexpected network request"),
    )
    def test_code_tag_import_is_reviewed_without_fetching_url(self, send):
        from citation.management.commands.zotero_import import Command

        data = dict.fromkeys(
            "abstractNote shortTitle url date accessDate archive archiveLocation libraryCatalog "
            "callNumber rights extra language pages ISSN volume issue series seriesText seriesTitle DOI".split(),
            "",
        )
        data.update(
            key="test-code-tag",
            title="Model",
            publicationTitle="Journal",
            creators=[],
            tags=[{"tag": "code: https://archive.example/model"}],
            dateAdded="2026-01-01T00:00:00Z",
            dateModified="2026-01-01T00:00:00Z",
        )
        article = Command().create_container_article(
            data, {"createdByUser": {"username": "tester", "name": "Test User"}}
        )
        article.refresh_from_db()
        self.assertEqual(article.status, models.Publication.Status.REVIEWED)
        send.assert_not_called()
