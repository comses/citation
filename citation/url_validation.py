"""Fetch archive URL status and headers from public HTTP(S) destinations."""

import ipaddress
import socket
from contextlib import closing
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter

MAX_REDIRECTS = 5


class _PublicAddressAdapter(HTTPAdapter):
    def __init__(self, address):
        self.address = address
        super().__init__()

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host, options = super().build_connection_pool_key_attributes(
            request, verify, cert
        )
        if host["scheme"] == "https":
            options.update(server_hostname=host["host"], assert_hostname=host["host"])
        host["host"] = str(self.address)
        return host, options


def _public_addresses(host, port):
    try:
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as error:
        raise requests.ConnectionError(str(error)) from error

    addresses = list(
        dict.fromkeys(ipaddress.ip_address(answer[4][0]) for answer in answers)
    )
    for address in addresses:
        if (
            not address.is_global
            or address.is_multicast
            or address.is_reserved
            or (
                address.version == 6
                and (address.sixtofour or address.teredo or address.is_site_local)
            )
        ):
            raise requests.exceptions.InvalidURL(
                "Archive URL resolves to a non-public address"
            )
    if not addresses:
        raise requests.ConnectionError("Archive URL has no resolved addresses")
    return addresses


def _fetch_headers(url):
    request = requests.Request("GET", url).prepare()
    parts = urlsplit(request.url)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
    ):
        raise requests.exceptions.InvalidURL(
            "Expected a public HTTP(S) URL without credentials"
        )

    request.headers["Host"] = parts.netloc
    port = (
        parts.port
        if parts.port is not None
        else (443 if parts.scheme == "https" else 80)
    )
    for address in _public_addresses(parts.hostname, port):
        # Send directly: no environment proxy, implicit redirects or second hostname lookup.
        with closing(_PublicAddressAdapter(address)) as adapter:
            try:
                with adapter.send(request, stream=True, timeout=3) as response:
                    return response  # Only status and headers are used after closing.
            except requests.ConnectionError as error:
                last_error = error
    raise last_error


def fetch_public_url_headers(url):
    try:
        for hop in range(MAX_REDIRECTS + 1):
            response = _fetch_headers(url)
            if not response.is_redirect:
                return response
            if hop == MAX_REDIRECTS:
                raise requests.TooManyRedirects("Archive URL redirect limit exceeded")
            url = urljoin(response.url, response.headers["Location"])
    except ValueError as error:
        raise requests.exceptions.InvalidURL(str(error)) from error
