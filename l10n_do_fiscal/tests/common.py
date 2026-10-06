"""A stand-in for the public taxpayer directory, so tests never call it."""

import json
from contextlib import contextmanager
from unittest.mock import patch

import requests

from ..tools import taxpayer_directory

INDEXA = {
    "taxId": "131793916",
    "kind": "rnc",
    "registeredName": "INDEXA SRL",
    "commercialName": "INDEXA",
    "registrationStatus": "active",
    "checksumStatus": "valid",
    "category": "PERSONA JURIDICA",
    "classification": None,
    "isElectronicInvoicer": True,
    "economicActivity": "SERVICIOS DE PROGRAMACION",
    "operationsStartedOn": "2023-03-01",
    "paymentRegime": "NORMAL",
    "dgiiStatus": "ACTIVO",
}


def directory_response(status, body=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode() if body is not None else b""
    response.headers.update(headers or {})
    return response


def taxpayer_response(**values):
    return directory_response(200, {"taxpayer": {**INDEXA, **values}})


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
        response = responses.get(path, directory_response(404, {"error": "not_found"}))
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
