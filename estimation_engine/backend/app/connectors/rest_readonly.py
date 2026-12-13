"""Bounded HTTPS JSON connector with no redirects and no stored credentials."""
from __future__ import annotations

import json
import re
import socket
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .common import bounded_read_retry, import_mapped_records, validate_https_url


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class RestReadOnlyConnector:
    def __init__(self, endpoint: str, bearer_token: str | None = None, *, opener=None):
        self.endpoint = validate_https_url(endpoint)
        self._token = bearer_token
        self._opener = opener or build_opener(_NoRedirect())

    def fetch(self, *, cursor: str | None = None, cursor_parameter: str = "modified_after") -> tuple[list[dict], str | None]:
        url = self.endpoint
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", cursor_parameter):
            raise ValueError("REST cursor parameter must be a simple query parameter name")
        if cursor:
            separator = "&" if "?" in url else "?"
            url += separator + urlencode({cursor_parameter: cursor})
        headers = {"Accept": "application/json"}
        if self._token:
            headers["Authorization"] = "Bearer " + self._token

        def is_transient(exc: Exception) -> bool:
            if isinstance(exc, HTTPError):
                return exc.code in {408, 429, 500, 502, 503, 504}
            if isinstance(exc, URLError):
                reason = exc.reason
                return isinstance(reason, (TimeoutError, ConnectionError, socket.timeout)) and not isinstance(reason, ssl.SSLError)
            return isinstance(exc, (TimeoutError, ConnectionError, socket.timeout))

        def retry_after_seconds(exc: Exception) -> float | None:
            if not isinstance(exc, HTTPError):
                return None
            value = exc.headers.get("Retry-After") if exc.headers else None
            try:
                return float(value) if value is not None else None
            except (TypeError, ValueError):
                return None

        request = Request(url, headers=headers, method="GET")
        response = bounded_read_retry(
            lambda: self._opener.open(request, timeout=10),
            retryable=is_transient,
            retry_after=retry_after_seconds,
        )
        with response:
            if response.status != 200:
                raise ValueError("REST connector returned non-200 status")
            raw = response.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("REST payload exceeds 2 MiB")
        payload = json.loads(raw)
        if isinstance(payload, list):
            records, cursor = payload, None
        elif isinstance(payload, dict):
            records, cursor = payload.get("items"), payload.get("next_cursor")
        else:
            raise ValueError("REST payload must be a list or {items,next_cursor}")
        if not isinstance(records, list) or len(records) > 1000 or any(not isinstance(item, dict) for item in records):
            raise ValueError("REST items must be at most 1,000 objects")
        return records, str(cursor) if cursor is not None else None

    def test_connection(self) -> dict:
        records, _ = self.fetch()
        return {"status": "connected", "read_only": True, "sample_count": len(records)}

    def sync(self, tenant_id: str, *, field_map: dict[str, str], kind: str, cursor: str | None = None, cursor_parameter: str = "modified_after", record_id_field: str = "id", connector_key: str | None = None) -> dict:
        records, cursor_out = self.fetch(cursor=cursor, cursor_parameter=cursor_parameter)
        mapping = dict(field_map)
        if "external_ref" not in mapping:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,127}", record_id_field):
                raise ValueError("REST record ID field must be a simple object key")
            if any(record.get(record_id_field) in (None, "") for record in records):
                raise ValueError("REST record ID field is missing; map an external reference or configure the source ID field")
            mapping["external_ref"] = record_id_field
        result = import_mapped_records(
            tenant_id, records, field_map=mapping, kind=kind,
            source_name="rest-knowledge.csv", source_url=self.endpoint,
            connector_type="rest", connector_key=connector_key,
        )
        result["next_cursor"] = cursor_out
        return result
