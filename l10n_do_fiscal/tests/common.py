"""A stand-in for the public taxpayer directory, so tests never call it."""

import json
from contextlib import contextmanager
from unittest.mock import patch

import requests

from ..tools import taxpayer_directory

# Verbatim answers of the live directory, GET https://api.indexa.do/v1/taxpayers/<RNC>: SUN LABS SRL on 2026-10-22,
# INDEXA SRL on 2026-10-06.
SUN_LABS_PAYLOAD = (
    '{"taxpayer":{"taxId":"133662574","kind":"rnc","registeredName":"SUN LABS SRL","commercialName":"SUN LABS",'
    '"registrationStatus":"active","checksumStatus":"checksum_valid","category":null,"isElectronicInvoicer":false,'
    '"economicActivity":"DISEÑO Y DESARROLLO DE SOFTWARE","operationsStartedOn":"2026-03-20",'
    '"paymentRegime":"RST","dgiiStatus":"ACTIVO","classification":null}}'
)
INDEXA_PAYLOAD = (
    '{"taxpayer":{"taxId":"131793916","kind":"rnc","registeredName":"INDEXA SRL","commercialName":"INDEXA",'
    '"registrationStatus":"active","checksumStatus":"checksum_valid","category":null,"isElectronicInvoicer":true,'
    '"economicActivity":"VENTA AL POR MAYOR DE SOFTWARE","operationsStartedOn":"2018-07-20",'
    '"paymentRegime":"NORMAL","dgiiStatus":"ACTIVO","classification":null}}'
)
SUN_LABS = json.loads(SUN_LABS_PAYLOAD)["taxpayer"]
INDEXA = json.loads(INDEXA_PAYLOAD)["taxpayer"]


def record_ecf_only_date(company):
    """Let `company` number B-series documents, as a company does once it records a date still to come."""
    company.l10n_do_fiscal_ecf_only_from = "2099-12-31"


def directory_response(status, body=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode() if body is not None else b""
    response.headers.update(headers or {})
    return response


def payload_response(payload):
    """A directory answer with the exact bytes the live directory sent."""
    response = directory_response(200)
    response._content = payload.encode()
    response.headers["Content-Type"] = "application/json; charset=utf-8"
    return response


def taxpayer_response(**values):
    return directory_response(200, {"taxpayer": {**INDEXA, **values}})


def error_response(status, code, headers=None):
    """A directory error, shaped as the directory sends it."""
    message = {
        "taxpayer_not_found": "The taxpayer was not found.",
        "rate_limited": "Too many requests.",
    }.get(code, "The request failed.")
    body = {"error": {"code": code, "message": message, "requestId": "00000000-0000-4000-8000-000000000000"}}
    return directory_response(status, body, headers)


@contextmanager
def fake_taxpayer_directory(responses):
    """Answer directory requests from ``responses``, keyed by the last path segment ("search" or a tax ID).

    A value is a ``requests.Response``, an exception to raise, or a list of them to answer in turn. A path
    without a value is not found. Yields the list of requests made, as ``(path, params)`` pairs. The client's
    cache, back-off, breaker, and budgets start empty.
    """
    requests_made = []
    real_get = requests.get

    def get(url, params=None, **kwargs):
        if not url.startswith(taxpayer_directory.DEFAULT_URL):
            # The browser tours reach Chrome through requests too.
            return real_get(url, params=params, **kwargs)
        path = url.rsplit("/", 1)[1]
        requests_made.append((path, params))
        response = responses.get(path, error_response(404, "taxpayer_not_found"))
        if isinstance(response, list):
            response = response.pop(0) if len(response) > 1 else response[0]
        if isinstance(response, Exception):
            raise response
        return response

    taxpayer_directory.reset()
    try:
        with patch.object(requests, "get", side_effect=get):
            yield requests_made
    finally:
        taxpayer_directory.reset()
