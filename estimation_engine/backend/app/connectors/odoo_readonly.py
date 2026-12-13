"""Read-only Odoo XML-RPC adapter; credentials remain request-local.

The adapter never invokes create/write/unlink. Returned vendor rates are
pending customer approval and do not become automatic prices on sync.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import ssl
import xmlrpc.client
from http.client import HTTPSConnection
from urllib.parse import urlparse

from ..customer_knowledge import import_tabular
from .common import bounded_read_retry


class TimeoutTransport(xmlrpc.client.SafeTransport):
    def make_connection(self, host):
        return HTTPSConnection(host, timeout=10)


def validated_base_url(base_url: str) -> str:
    parsed = urlparse(base_url.strip())
    allowed = {host.strip().lower() for host in os.environ.get("CUSTOMER_CONNECTOR_ALLOWLIST", "").split(",") if host.strip()}
    authority = parsed.netloc.lower()
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Connector URL must be a plain HTTPS origin")
    if authority not in allowed:
        raise ValueError("Connector host is not operator allowlisted")
    return base_url.rstrip("/")


def _relation_name(value) -> str | None:
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return str(value[1]).strip() or None
    return None


def _relation_id(value) -> int | None:
    if isinstance(value, (list, tuple)) and value:
        try:
            return int(value[0])
        except (TypeError, ValueError):
            return None
    return None


class OdooReadOnlyConnector:
    def __init__(self, base_url: str, database: str, username: str, password: str, *, common=None, models=None):
        self.base_url = validated_base_url(base_url)
        if not database or not username or not password:
            raise ValueError("Odoo database, user and password/API key are required")
        self.database, self.username, self._password = database, username, password
        self._common = common or xmlrpc.client.ServerProxy(self.base_url + "/xmlrpc/2/common", transport=TimeoutTransport(), allow_none=True)
        self._models = models or xmlrpc.client.ServerProxy(self.base_url + "/xmlrpc/2/object", transport=TimeoutTransport(), allow_none=True)
        self._uid: int | None = None

    @staticmethod
    def _retryable_rpc_error(exc: Exception) -> bool:
        if isinstance(exc, xmlrpc.client.ProtocolError):
            return exc.errcode in {408, 429, 500, 502, 503, 504}
        return isinstance(exc, OSError) and not isinstance(exc, ssl.SSLError)

    def _read_rpc(self, operation):
        return bounded_read_retry(operation, retryable=self._retryable_rpc_error)

    def test_connection(self) -> dict:
        uid = self._read_rpc(lambda: self._common.authenticate(self.database, self.username, self._password, {}))
        if not isinstance(uid, int) or uid <= 0:
            raise ValueError("Odoo authentication failed")
        self._uid = uid
        # Read-only capability check; no credentials are returned or logged.
        self._read_rpc(lambda: self._models.execute_kw(
            self.database, uid, self._password, "product.template", "search_read", [[]], {"fields": ["id"], "limit": 1},
        ))
        return {"status": "connected", "read_only": True}

    def _search_read(self, model: str, fields: list[str], *, modified_after: str | None = None, cursor: str | None = None, limit: int = 500, extra_domain: list | None = None) -> list[dict]:
        if self._uid is None:
            self.test_connection()
        if limit < 1 or limit > 500:
            raise ValueError("Odoo sync limit must be 1..500")
        if cursor:
            try:
                state = json.loads(cursor)
                write_date, record_id = state["write_date"], int(state["id"])
            except (TypeError, ValueError, KeyError, json.JSONDecodeError) as exc:
                raise ValueError("Invalid Odoo synchronization cursor") from exc
            cursor_domain = ["|", ["write_date", ">", write_date], "&", ["write_date", "=", write_date], ["id", ">", record_id]]
        else:
            cursor_domain = [["write_date", ">", modified_after]] if modified_after else []
        if extra_domain and cursor_domain:
            domain = ["&", *extra_domain, *cursor_domain]
        else:
            domain = extra_domain or cursor_domain
        result = self._read_rpc(lambda: self._models.execute_kw(
            self.database, self._uid, self._password, model, "search_read", [domain],
            {"fields": fields, "order": "write_date asc, id asc", "limit": limit},
        ))
        if not isinstance(result, list):
            raise ValueError("Unexpected Odoo response")
        return result

    def fetch_vendor_prices(self, *, modified_after: str | None = None, cursor: str | None = None, limit: int = 500) -> tuple[list[dict], str | None]:
        vendors = self._search_read(
            "product.supplierinfo",
            ["id", "product_tmpl_id", "partner_id", "price", "currency_id", "min_qty", "date_end", "write_date"],
            modified_after=modified_after, cursor=cursor, limit=limit,
        )
        template_ids = sorted({value for item in vendors if (value := _relation_id(item.get("product_tmpl_id")))})
        templates = {}
        if template_ids:
            if self._uid is None:
                self.test_connection()
            records = self._read_rpc(lambda: self._models.execute_kw(
                self.database, self._uid, self._password,
                "product.template", "read", [template_ids],
                {"fields": ["id", "name", "default_code", "uom_id", "attribute_line_ids"]},
            ))
            templates = {int(record["id"]): record for record in records}
        specifications = self._product_specifications(templates)
        normalized = []
        for item in vendors:
            template = templates.get(_relation_id(item.get("product_tmpl_id")))
            if template is None:
                continue
            currency = _relation_name(item.get("currency_id"))
            unit = _relation_name(template.get("uom_id"))
            supplier = _relation_name(item.get("partner_id"))
            price = item.get("price")
            if not (supplier and currency and re.fullmatch(r"[A-Z]{3}", currency.upper()) and unit and isinstance(price, (int, float)) and price > 0):
                continue
            normalized.append({
                "Référence": f"ODOO-SUPPLIERINFO-{item['id']}",
                "Désignation": str(template.get("name") or ""),
                "Unité": unit,
                "Prix unitaire HT": price,
                "Devise": currency.upper(),
                "Fournisseur": supplier,
                "Spécifications": json.dumps(specifications.get(_relation_id(item.get("product_tmpl_id")), {}), ensure_ascii=False),
                "Validité": item.get("date_end") or "",
            })
        last = vendors[-1] if vendors else None
        next_cursor = json.dumps({"write_date": str(last.get("write_date") or ""), "id": int(last["id"])}) if last else (cursor or modified_after)
        return normalized, next_cursor

    def _product_specifications(self, templates: dict[int, dict]) -> dict[int, dict]:
        """Read product attribute lines and values with read-only Odoo RPC calls."""
        output = {template_id: {} for template_id in templates}
        line_to_template = {
            line_id: template_id
            for template_id, template in templates.items()
            for line_id in (template.get("attribute_line_ids") or [])
            if isinstance(line_id, int)
        }
        if not line_to_template:
            return output
        lines = self._read_rpc(lambda: self._models.execute_kw(
            self.database, self._uid, self._password, "product.template.attribute.line", "read",
            [list(line_to_template)], {"fields": ["attribute_id", "value_ids"]},
        ))
        value_ids = sorted({value_id for line in lines for value_id in (line.get("value_ids") or []) if isinstance(value_id, int)})
        values = self._read_rpc(lambda: self._models.execute_kw(
            self.database, self._uid, self._password, "product.attribute.value", "read",
            [value_ids], {"fields": ["name"]},
        )) if value_ids else []
        names = {int(value["id"]): str(value.get("name") or "") for value in values}
        for line in lines:
            template_id = line_to_template.get(int(line.get("id", -1)))
            attribute = _relation_name(line.get("attribute_id"))
            options = [names[value_id] for value_id in line.get("value_ids") or [] if value_id in names]
            if template_id in output and attribute and options:
                output[template_id][attribute] = options
        return output

    def fetch_products(self, *, modified_after: str | None = None, cursor: str | None = None, limit: int = 500) -> tuple[list[dict], str | None]:
        products = self._search_read(
            "product.template", ["id", "name", "default_code", "uom_id", "attribute_line_ids", "description_sale", "write_date"],
            modified_after=modified_after, cursor=cursor, limit=limit,
        )
        templates = {int(product["id"]): product for product in products}
        specifications = self._product_specifications(templates)
        rows = []
        for product in products:
            product_id = int(product["id"])
            designation = str(product.get("name") or "").strip()
            if not designation:
                continue
            specs = {"technical_attributes": specifications.get(product_id, {})}
            if product.get("description_sale"):
                specs["sales_description"] = str(product["description_sale"]).strip()
            rows.append({
                "Référence": str(product.get("default_code") or f"ODOO-PRODUCT-{product_id}"),
                "Désignation": designation,
                "Unité": _relation_name(product.get("uom_id")) or "",
                "Spécifications": json.dumps(specs, ensure_ascii=False),
            })
        return rows, self._cursor_from_last(products, cursor, modified_after)

    def fetch_purchase_history(self, *, modified_after: str | None = None, cursor: str | None = None, limit: int = 500) -> tuple[list[dict], str | None]:
        lines = self._search_read(
            "purchase.order.line",
            ["id", "product_id", "product_qty", "product_uom", "price_unit", "currency_id", "partner_id", "order_id", "write_date", "qty_received", "qty_invoiced"],
            modified_after=modified_after, cursor=cursor, limit=limit,
            extra_domain=[["order_id.state", "in", ["purchase", "done"]]],
        )
        order_ids = sorted({_relation_id(line.get("order_id")) for line in lines if _relation_id(line.get("order_id"))})
        orders = {}
        if order_ids:
            records = self._read_rpc(lambda: self._models.execute_kw(
                self.database, self._uid, self._password, "purchase.order", "read", [order_ids],
                {"fields": ["name", "date_order", "state"]},
            ))
            orders = {int(record["id"]): record for record in records}
        rows = []
        for line in lines:
            designation = _relation_name(line.get("product_id"))
            unit = _relation_name(line.get("product_uom"))
            supplier = _relation_name(line.get("partner_id"))
            currency = _relation_name(line.get("currency_id"))
            price, quantity = line.get("price_unit"), line.get("product_qty")
            order = orders.get(_relation_id(line.get("order_id")), {})
            if not (designation and unit and supplier and currency and isinstance(price, (int, float)) and price > 0 and isinstance(quantity, (int, float)) and quantity > 0 and re.fullmatch(r"[A-Z]{3}", currency.upper())):
                continue
            rows.append({
                "Référence": f"ODOO-PO-LINE-{line['id']}", "Désignation": designation,
                "Unité": unit, "Quantité": quantity, "Prix unitaire HT": price,
                "Devise": currency.upper(), "Fournisseur": supplier,
                "Spécifications": json.dumps({
                    "purchase_order": order.get("name"), "order_date": order.get("date_order"),
                    "order_state": order.get("state"), "quantity_received": line.get("qty_received"),
                    "quantity_invoiced": line.get("qty_invoiced"),
                }, ensure_ascii=False),
            })
        return rows, self._cursor_from_last(lines, cursor, modified_after)

    @staticmethod
    def _cursor_from_last(records: list[dict], cursor: str | None, modified_after: str | None) -> str | None:
        last = records[-1] if records else None
        return json.dumps({"write_date": str(last.get("write_date") or ""), "id": int(last["id"])}) if last else (cursor or modified_after)

    @staticmethod
    def _decode_sync_cursor(cursor: str | None) -> dict[str, str | None]:
        if not cursor:
            return {}
        try:
            decoded = json.loads(cursor)
        except (TypeError, ValueError, json.JSONDecodeError):
            return {"vendor_prices": cursor}
        if isinstance(decoded, dict) and set(decoded) == {"write_date", "id"}:
            return {"vendor_prices": cursor}
        return decoded if isinstance(decoded, dict) else {"vendor_prices": cursor}

    def sync_customer_data(self, tenant_id: str, *, cursor: str | None = None, limit: int = 500, connector_key: str | None = None) -> dict:
        """Synchronize products, supplier prices and confirmed purchase history."""
        from ..customer_knowledge import import_tabular

        cursors = self._decode_sync_cursor(cursor)
        streams = (
            ("products", self.fetch_products, "supplier_catalogue", "odoo-products.csv"),
            ("vendor_prices", self.fetch_vendor_prices, "supplier_catalogue", "odoo-vendor-prices.csv"),
            ("purchase_history", self.fetch_purchase_history, "historical_quote", "odoo-purchase-history.csv"),
        )
        seen = imported_count = rejected = 0
        stream_status = {}
        next_cursors = dict(cursors)
        for name, fetch, kind, filename in streams:
            rows, cursor_out = fetch(cursor=cursors.get(name), limit=limit)
            if cursor_out is not None:
                next_cursors[name] = cursor_out
            if not rows:
                stream_status[name] = "no_changes"
                continue
            fieldnames = list(dict.fromkeys(field for row in rows for field in row))
            output = io.StringIO()
            writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            result = import_tabular(
                tenant_id, filename, output.getvalue().encode("utf-8"), kind=kind,
                source_url=self.base_url, connector_type="odoo", connector_key=connector_key,
            )
            seen += int(result.get("rows_seen") or 0)
            imported_count += int(result.get("rows_imported") or 0)
            rejected += int(result.get("rows_rejected") or 0)
            stream_status[name] = str(result.get("status") or "completed")
        status = "completed" if any(value.startswith("completed") for value in stream_status.values()) else "no_changes"
        return {
            "status": status, "rows_seen": seen, "rows_imported": imported_count,
            "rows_rejected": rejected, "stream_status": stream_status,
            "next_cursor": json.dumps(next_cursors, sort_keys=True),
        }

    def sync_vendor_prices(self, tenant_id: str, *, modified_after: str | None = None, cursor: str | None = None, limit: int = 500, connector_key: str | None = None) -> dict:
        rows, cursor_out = self.fetch_vendor_prices(modified_after=modified_after, cursor=cursor, limit=limit)
        if not rows:
            return {"status": "no_changes", "rows_imported": 0, "next_cursor": cursor_out}
        stream = io.StringIO()
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        result = import_tabular(
            tenant_id, "odoo-vendor-prices.csv", stream.getvalue().encode("utf-8"),
            kind="supplier_catalogue", source_url=self.base_url, connector_type="odoo", connector_key=connector_key,
        )
        result["next_cursor"] = cursor_out
        return result
