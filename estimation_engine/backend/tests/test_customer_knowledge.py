import io

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.customer_knowledge import parse_tabular


def test_ollama_embedding_batch_validates_count_and_converts_vectors(monkeypatch):
    from app.ai.ollama import OllamaService, OllamaError

    service = OllamaService()
    calls = []
    monkeypatch.setattr(service, "_post_json", lambda path, payload: calls.append((path, payload)) or {
        "embeddings": [[1, 0], [0, 1]],
    })
    vectors = service.embed_many(["one", "two"], model="bge-m3")
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    assert calls == [("/api/embed", {"model": "bge-m3", "input": ["one", "two"]})]
    monkeypatch.setattr(service, "_post_json", lambda *_args: {"embeddings": [[1.0]]})
    with pytest.raises(OllamaError, match="incomplete"):
        service.embed_many(["one", "two"])


def test_customer_preview_uses_shared_estimator_and_requires_eligible_source(monkeypatch):
    from datetime import date, timedelta
    from app.api import customer_knowledge as api

    def candidate(*, eligible=True, unit="u"):
        return {
            "item_id": "tenant-item-1", "kind": "supplier_catalogue", "supplier_name": "Tenant Supplier",
            "reference": "PUMP-1", "designation": "Pompe centrifuge 2 kW", "unit": unit,
            "price_ht": 1200, "currency": "MAD", "score": 100, "match_reasons": ["exact designation"],
            "source_name": "approved-catalogue.xlsx", "source_row": 7,
            "valid_until": (date.today() + timedelta(days=30)).isoformat(),
            "specifications": {"power_kw": 2}, "automatic_price_eligible": eligible,
        }

    monkeypatch.setattr(api.kb, "match_items", lambda *_args, **_kwargs: [candidate()])
    request = api.EstimateRequest(lines=[api.EstimateLine(
        designation="Pompe centrifuge 2 kW", quantity=2, unit="u", scope="product",
        line_key="line-a", source_reference="DPGF.xlsx:1:12",
    )])
    result = api._preview("tenant-a", request)
    line = result["lines"][0]
    assert result["auto_priced_lines"] == 1
    assert result["subtotal_priced_ht"] == 2400
    assert line["unit_price_ht"] == 1200 and line["total_ht"] == 2400
    assert line["price_source"] == "approved-catalogue.xlsx" and line["price_source_row"] == 7
    assert line["source_reference"] == "DPGF.xlsx:1:12"

    monkeypatch.setattr(api.kb, "match_items", lambda *_args, **_kwargs: [candidate(eligible=False)])
    unresolved = api._preview("tenant-a", request)
    assert unresolved["auto_priced_lines"] == 0
    assert unresolved["unresolved_lines"] == 1
    assert unresolved["lines"][0]["unit_price_ht"] is None


def test_customer_estimate_prices_labor_and_decomposes_source_backed_work_components(monkeypatch):
    from app.api import customer_knowledge as api

    labor_designation = "Heure equipe pose reseau hydraulique"
    work_designation = "Fourniture et pose tube PPR DN25"
    work_components = [
        {
            "kind": "material", "designation": "Tube PPR DN25", "input_unit": "m",
            "quantity_per_output": 1.5, "unit_price_ht": 20, "currency": "MAD",
            "price_basis": "supplier_listed_ht", "source_file": "materials.csv", "source_row": 8,
        },
        {
            "kind": "labor", "designation": "Poseur", "input_unit": "h",
            "quantity_per_output": 0.25, "unit_price_ht": 80, "currency": "MAD",
            "price_basis": "labor_rate_ht", "source_file": "labor.csv", "source_row": 3,
            "productivity": "4 m per labor-hour",
        },
        {
            "kind": "equipment", "designation": "Outillage de pose", "input_unit": "h",
            "quantity_per_output": 0.1, "unit_price_ht": 65, "currency": "MAD",
            "price_basis": "equipment_rate_ht", "source_file": "equipment.csv", "source_row": 5,
        },
    ]

    def candidate(kind, designation, unit, price, source_name, source_row, specifications=None):
        return {
            "item_id": f"tenant-{kind}", "kind": kind, "supplier_name": "Synthetic test source",
            "reference": f"REF-{kind}", "designation": designation, "unit": unit,
            "price_ht": price, "currency": "MAD", "score": 100,
            "match_reasons": ["exact designation"], "source_name": source_name,
            "source_row": source_row, "source_url": None, "valid_until": "2099-12-31",
            "specifications": specifications or {}, "automatic_price_eligible": True,
        }

    def match_items(_tenant_id, query, *, unit, limit, allowed_kinds):
        assert limit == 5
        if query == labor_designation:
            assert "labor_rate" in allowed_kinds
            return [candidate("labor_rate", labor_designation, unit, 80, "labor-rates.csv", 3)]
        assert query == work_designation
        assert "installed_work_rate" in allowed_kinds
        return [candidate(
            "installed_work_rate", work_designation, unit, 56.5, "work-rates.xlsx", 12,
            {"work_rate_components": work_components},
        )]

    monkeypatch.setattr(api.kb, "match_items", match_items)
    request = api.EstimateRequest(currency="MAD", lines=[
        api.EstimateLine(designation=labor_designation, quantity=2, unit="h", scope="installed_work"),
        api.EstimateLine(designation=work_designation, quantity=10, unit="m", scope="installed_work"),
    ])

    result = api._preview("tenant-a", request)

    labor, work = result["lines"]
    assert result["auto_priced_lines"] == 2 and result["unresolved_lines"] == 0
    assert labor["total_ht"] == 160 and labor["price_source"] == "labor-rates.csv"
    assert work["unit_price_ht"] == 56.5 and work["total_ht"] == 565
    assert work["price_source"] == "work-rates.xlsx" and work["price_source_row"] == 12
    assert [component["kind"] for component in work["cost_breakdown"]["components"]] == [
        "material", "labor", "equipment",
    ]
    assert [component["source_row"] for component in work["cost_breakdown"]["components"]] == [8, 3, 5]
    assert work["cost_breakdown"]["unit_rate_ht"] == 56.5


def test_customer_api_imports_and_estimates_tenant_labor_and_installed_work_rates(monkeypatch):
    import csv
    import json
    from fastapi import FastAPI
    from app.db_unified import init_db_unified
    import app.customer_knowledge as knowledge
    from app.api import customer_knowledge as api

    init_db_unified()
    tenant_id, key = knowledge.new_tenant("Synthetic work-rate integration fixture")
    app = FastAPI()
    app.include_router(api.router, prefix="/api/v1/customer-knowledge")
    client = TestClient(app)
    monkeypatch.setattr(knowledge, "_embed_in_batches", lambda _texts: ([], None))

    labor_designation = "Heure equipe pose reseau hydraulique"
    work_designation = "Fourniture et pose tube PPR DN25"
    components = [
        {"kind": "material", "designation": "Tube PPR DN25", "input_unit": "m",
         "quantity_per_output": 1.5, "unit_price_ht": 20, "currency": "MAD",
         "price_basis": "supplier_listed_ht", "source_file": "materials.csv", "source_row": 8},
        {"kind": "labor", "designation": "Poseur", "input_unit": "h",
         "quantity_per_output": 0.25, "unit_price_ht": 80, "currency": "MAD",
         "price_basis": "labor_rate_ht", "source_file": "labor.csv", "source_row": 3,
         "productivity": "4 m per labor-hour"},
        {"kind": "equipment", "designation": "Outillage de pose", "input_unit": "h",
         "quantity_per_output": 0.1, "unit_price_ht": 65, "currency": "MAD",
         "price_basis": "equipment_rate_ht", "source_file": "equipment.csv", "source_row": 5},
    ]

    def csv_bytes(row):
        stream = io.StringIO()
        writer = csv.writer(stream)
        writer.writerow(["Reference", "Designation", "Unit", "Unit price excl tax", "Currency", "Valid until", "Technical specs"])
        writer.writerow(row)
        return stream.getvalue().encode()

    try:
        headers = {"X-Customer-Key": key}
        labor = client.post(
            "/api/v1/customer-knowledge/imports/tabular", headers=headers,
            data={"kind": "labor_rate", "supplier_name": "Synthetic labor fixture"},
            files={"file": ("labor-rates.csv", csv_bytes([
                "LAB-1", labor_designation, "h", 80, "MAD", "2099-12-31", "",
            ]), "text/csv")},
        )
        work = client.post(
            "/api/v1/customer-knowledge/imports/tabular", headers=headers,
            data={"kind": "installed_work_rate", "supplier_name": "Synthetic work fixture"},
            files={"file": ("work-rates.csv", csv_bytes([
                "WORK-1", work_designation, "m", 56.5, "MAD", "2099-12-31",
                json.dumps({"work_rate_components": components}),
            ]), "text/csv")},
        )
        assert labor.status_code == work.status_code == 200
        assert labor.json()["rows_imported"] == work.json()["rows_imported"] == 1

        items = client.get("/api/v1/customer-knowledge/items", headers=headers).json()["items"]
        for item in items:
            approved = client.post(
                f"/api/v1/customer-knowledge/items/{item['item_id']}/approve", headers=headers,
                json={"reason": "Synthetic integration fixture only"},
            )
            assert approved.status_code == 200
            reviewed_item = next(item for item in client.get("/api/v1/customer-knowledge/items", headers=headers).json()["items"]
                                 if item["item_id"] == approved.json()["item_id"])
            assert reviewed_item["approval_reason"] == "Synthetic integration fixture only"

        estimate = client.post(
            "/api/v1/customer-knowledge/estimate/preview", headers=headers,
            json={"currency": "MAD", "lines": [
                {"designation": labor_designation, "quantity": 2, "unit": "h", "scope": "installed_work"},
                {"designation": work_designation, "quantity": 10, "unit": "m", "scope": "installed_work"},
            ]},
        )
        assert estimate.status_code == 200, estimate.text
        result = estimate.json()
        labor_line, work_line = result["lines"]
        assert result["auto_priced_lines"] == 2 and result["unresolved_lines"] == 0
        assert labor_line["total_ht"] == 160 and labor_line["price_source"] == "labor-rates.csv"
        assert work_line["unit_price_ht"] == 56.5 and work_line["total_ht"] == 565
        assert work_line["price_source"] == "work-rates.csv" and work_line["price_source_row"] == 2
        assert [part["kind"] for part in work_line["cost_breakdown"]["components"]] == ["material", "labor", "equipment"]
        assert [part["source_row"] for part in work_line["cost_breakdown"]["components"]] == [8, 3, 5]
    finally:
        client.close()
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id=?", (tenant_id,))


def test_personal_key_exchange_uses_tenant_bound_http_only_session_with_csrf(monkeypatch):
    import app.customer_knowledge as knowledge
    from fastapi import FastAPI
    from app.api import customer_knowledge as api

    tenant_a = tenant_b = None
    try:
        tenant_a, key_a = knowledge.new_tenant("Session tenant A")
        tenant_b, key_b = knowledge.new_tenant("Session tenant B")
        app = FastAPI()
        app.include_router(api.router, prefix="/api/v1/customer-knowledge")
        client_a = TestClient(app, base_url="https://testserver")
        client_b = TestClient(app, base_url="https://testserver")
        login_a = client_a.post("/api/v1/customer-knowledge/auth/session", json={"api_key": key_a})
        login_b = client_b.post("/api/v1/customer-knowledge/auth/session", json={"api_key": key_b})
        assert login_a.status_code == login_b.status_code == 200
        cookie = login_a.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "max-age=43200" in cookie and "secure" in cookie
        assert key_a not in login_a.text
        session_a = login_a.json()
        csrf_a = session_a["csrf_token"]
        assert session_a["tenant_id"] == tenant_a and session_a["role"] == "owner"
        session_b = login_b.json()
        assert client_a.get("/api/v1/customer-knowledge/auth/session").json()["user_id"] == session_a["user_id"]

        blocked = client_a.post("/api/v1/customer-knowledge/dossiers", json={"name": "CSRF must block"})
        assert blocked.status_code == 403
        created = client_a.post(
            "/api/v1/customer-knowledge/dossiers", headers={"X-CSRF-Token": csrf_a},
            json={"name": "Tenant A session dossier"},
        )
        assert created.status_code == 200, created.text
        dossier_id = created.json()["dossier_id"]
        assert client_b.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}").status_code == 404
        forged_csrf = client_b.post(
            "/api/v1/customer-knowledge/dossiers", headers={"X-CSRF-Token": csrf_a},
            json={"name": "Cross-session CSRF must block"},
        )
        assert forged_csrf.status_code == 403
        allowed_b = client_b.post(
            "/api/v1/customer-knowledge/dossiers", headers={"X-CSRF-Token": session_b["csrf_token"]},
            json={"name": "Tenant B session dossier"},
        )
        assert allowed_b.status_code == 200

        signed_out = client_a.delete("/api/v1/customer-knowledge/auth/session", headers={"X-CSRF-Token": csrf_a})
        assert signed_out.status_code == 204
        assert client_a.get("/api/v1/customer-knowledge/auth/session").status_code == 401
    finally:
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_a, tenant_b))


def test_customer_preview_blocks_cross_document_conflict_and_rejects_unit_mismatch(monkeypatch):
    from app.api import customer_knowledge as api

    def candidate(unit):
        return {
            "item_id": "tenant-item-1", "kind": "supplier_catalogue", "supplier_name": "Tenant Supplier",
            "reference": "VALVE-1", "designation": "Vanne DN50", "unit": unit,
            "price_ht": 500, "currency": "MAD", "score": 100, "match_reasons": ["exact designation"],
            "source_name": "catalogue.csv", "source_row": 3, "valid_until": "2099-01-01",
            "specifications": {}, "automatic_price_eligible": True,
        }

    request = api.EstimateRequest(lines=[api.EstimateLine(
        designation="Vanne DN50", quantity=3, unit="u", scope="product", line_key="conflict-line",
    )])
    monkeypatch.setattr(api.kb, "match_items", lambda *_args, **_kwargs: [candidate("u")])
    conflict = api._preview("tenant-a", request, blocked_line_item_ids={"conflict-line"})
    assert conflict["unresolved_lines"] == 1
    assert "cross_document_conflict_requires_review" in conflict["lines"][0]["warnings"]

    monkeypatch.setattr(api.kb, "match_items", lambda *_args, **_kwargs: [candidate("m")])
    mismatch = api._preview("tenant-a", request)
    assert mismatch["unresolved_lines"] == 1
    assert mismatch["lines"][0]["unit_price_ht"] is None


def test_customer_relational_constraints_reject_cross_tenant_links():
    from psycopg.errors import ForeignKeyViolation
    from app.customer_knowledge import get_connection, new_tenant

    tenant_a, key_a = new_tenant("Relational isolation A")
    tenant_b, key_b = new_tenant("Relational isolation B")
    try:
        user_a = __import__("app.customer_knowledge", fromlist=["principal_for_key"]).principal_for_key(key_a).user_id
        user_b = __import__("app.customer_knowledge", fromlist=["principal_for_key"]).principal_for_key(key_b).user_id
        source_id = "relational-source-a"
        dossier_a, dossier_b = "relational-dossier-a", "relational-dossier-b"
        tender_a, tender_b = "relational-tender-a", "relational-tender-b"
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO customer_knowledge_sources (source_id,tenant_id,source_name,source_type,content_sha256) VALUES (?,?,?,?,?)",
                (source_id, tenant_a, "authorized.csv", "supplier_catalogue", "a" * 64),
            )
            conn.execute("INSERT INTO customer_dossiers (dossier_id,tenant_id,name) VALUES (?,?,?)", (dossier_a, tenant_a, "A"))
            conn.execute("INSERT INTO customer_dossiers (dossier_id,tenant_id,name) VALUES (?,?,?)", (dossier_b, tenant_b, "B"))
            for tenant, dossier, tender, suffix in (
                (tenant_a, dossier_a, tender_a, "a"), (tenant_b, dossier_b, tender_b, "b"),
            ):
                conn.execute(
                    """INSERT INTO customer_tender_uploads
                       (tender_id,tenant_id,dossier_id,source_name,source_sha256,source_bytes,extracted_lines)
                       VALUES (?,?,?,?,?,?,?::jsonb)""",
                    (tender, tenant, dossier, "source.csv", suffix * 64, b"source", "[]"),
                )

        with pytest.raises(ForeignKeyViolation):
            with get_connection() as conn:
                conn.execute(
                    """INSERT INTO customer_knowledge_items
                       (item_id,tenant_id,source_id,source_row,kind,designation,external_key,row_sha256)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    ("cross-item", tenant_b, source_id, 2, "supplier_catalogue", "Cross tenant", "cross-key", "b" * 64),
                )
        with pytest.raises(ForeignKeyViolation):
            with get_connection() as conn:
                conn.execute(
                    "INSERT INTO customer_api_keys (key_hash,tenant_id,user_id,key_name) VALUES (?,?,?,?)",
                    ("c" * 64, tenant_a, user_b, "wrong tenant membership"),
                )
        with pytest.raises(ForeignKeyViolation):
            with get_connection() as conn:
                conn.execute(
                    """INSERT INTO customer_tender_uploads
                       (tender_id,tenant_id,dossier_id,source_name,source_sha256,source_bytes,extracted_lines)
                       VALUES (?,?,?,?,?,?,?::jsonb)""",
                    ("cross-upload", tenant_b, dossier_a, "source.csv", "d" * 64, b"source", "[]"),
                )
        with pytest.raises(ForeignKeyViolation):
            with get_connection() as conn:
                conn.execute(
                    """INSERT INTO customer_dossier_line_corrections
                       (correction_id,tenant_id,dossier_id,tender_id,line_key,revision,previous_values,corrected_values,reason,changed_by)
                       VALUES (?,?,?,?,?,1,'{}'::jsonb,'{}'::jsonb,'test',?)""",
                    ("cross-correction-dossier", tenant_b, dossier_a, tender_b, "line-a", user_b),
                )
        with pytest.raises(ForeignKeyViolation):
            with get_connection() as conn:
                conn.execute(
                    """INSERT INTO customer_dossier_line_corrections
                       (correction_id,tenant_id,dossier_id,tender_id,line_key,revision,previous_values,corrected_values,reason,changed_by)
                       VALUES (?,?,?,?,?,1,'{}'::jsonb,'{}'::jsonb,'test',?)""",
                    ("cross-correction-upload", tenant_b, dossier_b, tender_a, "line-b", user_b),
                )
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_a, tenant_b))


def test_customer_match_uses_only_tenant_rows_and_local_embedding_rerank(monkeypatch):
    import app.customer_knowledge as knowledge

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, statement, params):
            self.alias_query = "customer_knowledge_aliases" in statement
            if self.alias_query:
                return self
            assert "i.tenant_id=? AND s.tenant_id=?" in statement
            assert params[:2] == ("tenant-a", "tenant-a")
            assert params[2] == "conduit | air"
            return self

        def fetchall(self):
            if self.alias_query:
                return []
            return [{
                "item_id": "tenant-a-item", "kind": "supplier_catalogue", "supplier_name": "Local",
                "reference": "VENT-1", "designation": "Conduit aéraulique rectangulaire", "unit": "u",
                "price_ht": None, "list_price_ht": None, "discount_pct": None, "currency": "MAD",
                "specifications": {}, "source_url": None, "valid_until": None, "source_row": 2,
                "source_name": "catalogue.csv", "approval_status": "pending",
                "embedding_json": [1.0, 0.0], "embedding_model": "test-model",
            }]

    monkeypatch.setattr(knowledge, "get_connection", Connection)
    monkeypatch.setattr(knowledge, "build_embedding_provider", lambda: (lambda _text: [1.0, 0.0], "test-model"))
    import numpy as np
    monkeypatch.setattr(knowledge, "_load_tenant_semantic_index", lambda *_args: {
        "ids": ["tenant-a-item"], "positions": {"tenant-a-item": 0},
        "matrix": np.asarray([[1.0, 0.0]], dtype=np.float32), "truncated": False,
    })
    results = knowledge.match_items("tenant-a", "conduit air", limit=3)
    assert len(results) == 1
    assert "embedding similarity" in results[0]["match_reasons"]
    assert "embedding_json" not in results[0] and "embedding_model" not in results[0]


def test_semantic_provider_failure_is_cooled_down_while_lexical_matches_continue(monkeypatch):
    import app.customer_knowledge as knowledge

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, statement, _params):
            self._alias_query = "customer_knowledge_aliases" in statement
            return self

        def fetchall(self):
            if getattr(self, "_alias_query", False):
                return []
            return [{
                "item_id": "tenant-a-item", "kind": "supplier_catalogue", "supplier_name": "Local",
                "reference": "PIPE-1", "designation": "Copper water pipe", "unit": "m",
                "price_ht": None, "list_price_ht": None, "discount_pct": None, "currency": "MAD",
                "specifications": {}, "source_url": None, "valid_until": None, "source_row": 2,
                "source_name": "catalogue.csv", "approval_status": "pending",
            }]

    calls = []

    def unavailable(_query):
        calls.append(1)
        raise RuntimeError("local embedding model unavailable")

    monkeypatch.setattr(knowledge, "get_connection", Connection)
    monkeypatch.setattr(knowledge, "build_embedding_provider", lambda: (unavailable, "test-model"))
    monkeypatch.setattr(knowledge, "_load_tenant_semantic_index", lambda *_args: {"ids": [], "matrix": [], "truncated": False})
    monkeypatch.setattr(knowledge, "_semantic_failure_until", {})

    first = knowledge.match_items("tenant-a", "copper water pipe", limit=3)
    second = knowledge.match_items("tenant-a", "copper pipe", limit=3)

    assert len(first) == len(second) == 1
    assert calls == [1]


def test_semantic_retrieval_finds_candidate_without_lexical_overlap(monkeypatch):
    import numpy as np
    import app.customer_knowledge as knowledge

    row = {
        "item_id": "tenant-only-item", "kind": "supplier_catalogue", "supplier_name": "Private supplier",
        "reference": "PPR-25", "designation": "Tube PPR DN25", "unit": "m", "price_ht": 12.5,
        "list_price_ht": None, "discount_pct": None, "currency": "MAD", "specifications": {},
        "source_url": None, "valid_until": None, "source_row": 2, "source_name": "tenant.csv",
        "approval_status": "pending",
    }

    class Connection:
        fetched = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, statement, params):
            if "customer_knowledge_aliases" in statement:
                self.fetched = []
                return self
            assert "i.tenant_id=? AND s.tenant_id=?" in statement
            assert params[:2] == ("tenant-a", "tenant-a")
            self.fetched = [row] if "i.item_id IN (" in statement else []
            return self

        def fetchall(self):
            return self.fetched

    monkeypatch.setattr(knowledge, "get_connection", Connection)
    monkeypatch.setattr(knowledge, "build_embedding_provider", lambda: (lambda _text: [1.0, 0.0], "test-model"))
    monkeypatch.setattr(knowledge, "_load_tenant_semantic_index", lambda *_args: {
        "ids": ["tenant-only-item"], "positions": {"tenant-only-item": 0},
        "matrix": np.asarray([[1.0, 0.0]], dtype=np.float32), "truncated": False,
    })
    results = knowledge.match_items("tenant-a", "copper cable tray", limit=5)
    assert len(results) == 1 and results[0]["item_id"] == "tenant-only-item"
    assert "embedding similarity" in results[0]["match_reasons"]
    assert results[0]["automatic_price_eligible"] is False


def test_specific_catalogue_designation_inside_long_boq_label_can_pass_price_evidence_gate(monkeypatch):
    import app.customer_knowledge as knowledge

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, _statement, _params):
            self._alias_query = "customer_knowledge_aliases" in _statement
            return self

        def fetchall(self):
            if self._alias_query:
                return []
            return [{
                "item_id": "approved-ppr-20", "kind": "supplier_catalogue", "supplier_name": "Tenant supplier",
                "reference": "PPR-20", "designation": "PPR diamètre Ø20", "unit": "ML",
                "price_ht": 1200, "list_price_ht": 1200, "discount_pct": None, "currency": "MAD",
                "specifications": {}, "source_url": None, "valid_until": "2099-12-31", "source_row": 2,
                "source_name": "tenant-catalogue.csv", "approval_status": "approved",
            }]

    monkeypatch.setattr(knowledge, "get_connection", Connection)
    monkeypatch.setattr(knowledge, "build_embedding_provider", lambda: (None, None))
    results = knowledge.match_items(
        "tenant-a", "RESEAU INTERIEUR Tube en PPR PPR diamètre Ø20 Le mètre linéaire", unit="m", limit=5,
    )
    assert results and results[0]["item_id"] == "approved-ppr-20"
    assert results[0]["exact_reference_or_designation"] is True
    assert results[0]["unit_compatible"] is True
    assert results[0]["technical_guard_passed"] is True
    assert results[0]["score"] >= 40
    assert results[0]["automatic_price_eligible"] is True


def test_customer_alias_memory_is_reviewed_tenant_scoped_and_does_not_bypass_price_gates(monkeypatch):
    from fastapi import FastAPI
    import app.customer_knowledge as knowledge
    from app.api import customer_knowledge as api
    from app.db_unified import init_db_unified

    init_db_unified()
    tenant_a, key_a = knowledge.new_tenant("Alias memory tenant A")
    tenant_b, key_b = knowledge.new_tenant("Alias memory tenant B")
    monkeypatch.setattr(knowledge, "_embed_in_batches", lambda _texts, **_kwargs: ([], None))
    monkeypatch.setattr(knowledge, "build_embedding_provider", lambda: (None, None))
    app_instance = FastAPI()
    app_instance.include_router(api.router, prefix="/api/v1/customer-knowledge")
    client = TestClient(app_instance)
    headers_a = {"X-Customer-Key": key_a}
    headers_b = {"X-Customer-Key": key_b}
    try:
        imported = client.post(
            "/api/v1/customer-knowledge/imports/tabular", headers=headers_a,
            data={"kind": "supplier_catalogue"},
            files={"file": ("alias-catalogue.csv",
                b"Reference,Designation,Unit,Unit price excl tax,Currency,Valid until\nPPR20,Tube polypro 20 mm,m,35,MAD,2099-12-31\n",
                "text/csv")},
        )
        assert imported.status_code == 200, imported.text
        item_id = client.get("/api/v1/customer-knowledge/items", headers=headers_a).json()["items"][0]["item_id"]
        added = client.post(
            f"/api/v1/customer-knowledge/items/{item_id}/aliases", headers=headers_a,
            json={"alias": "tube polypropylene diameter 20 mm", "reason": "Confirmed against this supplier catalogue reference."},
        )
        assert added.status_code == 201, added.text
        assert added.json()["created_by"]
        assert client.get(f"/api/v1/customer-knowledge/items/{item_id}/aliases", headers=headers_b).status_code == 404
        match_a = client.post(
            "/api/v1/customer-knowledge/match", headers=headers_a,
            json={"designation": "tube polypropylene diameter 20 mm", "unit": "m"},
        ).json()["items"]
        match_b = client.post(
            "/api/v1/customer-knowledge/match", headers=headers_b,
            json={"designation": "tube polypropylene diameter 20 mm", "unit": "m"},
        ).json()["items"]
        assert match_a and match_a[0]["item_id"] == item_id
        assert match_a[0]["matched_customer_alias"] == "tube polypropylene diameter 20 mm"
        assert match_a[0]["automatic_price_eligible"] is False
        assert match_b == []
    finally:
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_a, tenant_b))


def test_customer_catalogue_import_persists_embedding_with_tenant_row(monkeypatch):
    import app.customer_knowledge as knowledge

    tenant_id, _key = knowledge.new_tenant("Embedding persistence fixture")
    monkeypatch.setattr(knowledge, "_embed_in_batches", lambda texts: ([[0.25, 0.75] for _ in texts], "test-model"))
    try:
        result = knowledge.import_tabular(
            tenant_id, "catalogue.csv",
            b"Designation;Unit;Unit price excl tax;Currency\nTube PPR DN25;m;12.5;MAD\n",
            kind="supplier_catalogue",
        )
        assert result["semantic_index"] == "ready" and result["semantic_indexed_rows"] == 1
        with knowledge.get_connection() as conn:
            row = conn.execute(
                "SELECT embedding_json,embedding_model FROM customer_knowledge_items WHERE tenant_id=?",
                (tenant_id,),
            ).fetchone()
        assert row["embedding_json"] == [0.25, 0.75] and row["embedding_model"] == "test-model"
    finally:
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id=?", (tenant_id,))


def test_semantic_retrieval_finds_late_catalogue_item_and_excludes_other_tenant(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from psycopg.types.json import Json
    from app.api import customer_knowledge as api
    import app.customer_knowledge as knowledge

    tenant_a, key_a = knowledge.new_tenant("Semantic scale tenant A")
    tenant_b, key_b = knowledge.new_tenant("Semantic isolation tenant B")
    model = "test-semantic-scale"
    try:
        with knowledge.get_connection() as conn:
            for tenant_id, source_id, source_name in (
                (tenant_a, "source-a", "a.csv"), (tenant_b, "source-b", "b.csv"),
            ):
                conn.execute(
                    "INSERT INTO customer_knowledge_sources (source_id,tenant_id,source_name,source_type,content_sha256) VALUES (?,?,?,?,?)",
                    (source_id, tenant_id, source_name, "supplier_catalogue", ("a" if tenant_id == tenant_a else "b") * 64),
                )
            distractors = []
            for number in range(1000):
                distractors.append((
                    f"tenant-a-item-{number:04d}", tenant_a, "source-a", number + 1,
                    f"Tenant A indexed fixture {number:04d}", f"a-{number:04d}",
                    Json([1.0, 0.0]), model,
                ))
            distractors.append((
                "tenant-a-item-1000", tenant_a, "source-a", 1001,
                "Tenant A semantic target late in catalogue", "a-target",
                Json([0.0, 1.0]), model,
            ))
            distractors.append((
                "tenant-b-perfect-match", tenant_b, "source-b", 1,
                "Tenant B private semantic match", "b-private",
                Json([0.0, 1.0]), model,
            ))
            conn.executemany(
                """INSERT INTO customer_knowledge_items
                   (item_id,tenant_id,source_id,source_row,kind,designation,unit,price_ht,currency,
                    specifications,external_key,row_sha256,embedding_json,embedding_model)
                   VALUES (?,?,?,?,'supplier_catalogue',?,'u',10,'MAD','{}'::jsonb,?,?,?,?)""",
                [(item_id, org, source_id, source_row, designation, external_key,
                  f"hash-{item_id}", embedding, embedding_model)
                 for item_id, org, source_id, source_row, designation, external_key, embedding, embedding_model in distractors],
            )
        monkeypatch.setattr(knowledge, "build_embedding_provider", lambda: (lambda _query: [0.0, 1.0], model))
        matches = knowledge.match_items(tenant_a, "unmatched ceramic firefighting fixture", limit=5)
        assert matches and matches[0]["item_id"] == "tenant-a-item-1000"
        assert all("tenant-b" not in match["item_id"] for match in matches)
        assert matches[0]["semantic_search_limited"] is False
        app_instance=FastAPI()
        app_instance.include_router(api.router,prefix="/api/v1/customer-knowledge")
        with TestClient(app_instance) as client:
            cursor=None
            page_ids=[]
            for _ in range(12):
                params={"limit":100}
                if cursor:
                    params["cursor"]=cursor
                page=client.get("/api/v1/customer-knowledge/items",headers={"X-Customer-Key":key_a},params=params)
                assert page.status_code==200, page.text
                data=page.json()
                page_ids.extend(item["item_id"] for item in data["items"])
                cursor=data["next_cursor"]
                if not cursor:
                    break
            assert len(page_ids)==1001 and len(set(page_ids))==1001
            other=client.get("/api/v1/customer-knowledge/items",headers={"X-Customer-Key":key_b},params={"limit":100})
            assert other.status_code==200 and [item["item_id"] for item in other.json()["items"]]==["tenant-b-perfect-match"]
            assert client.get("/api/v1/customer-knowledge/items",headers={"X-Customer-Key":key_a},params={"cursor":"not-a-valid-cursor"}).status_code==422
    finally:
        with knowledge._semantic_index_lock:
            for cache_key in list(knowledge._semantic_index_cache):
                if cache_key[0] in {tenant_a, tenant_b}:
                    knowledge._semantic_index_cache.pop(cache_key, None)
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_a, tenant_b))


def test_semantic_retrieval_streams_past_the_bounded_memory_index(monkeypatch):
    from psycopg.types.json import Json
    import app.customer_knowledge as knowledge

    tenant_a, _key_a = knowledge.new_tenant("Streaming semantic tenant A")
    tenant_b, _key_b = knowledge.new_tenant("Streaming semantic tenant B")
    model = "test-streamed-semantic-index"
    try:
        with knowledge.get_connection() as conn:
            for tenant_id, source_id, marker in ((tenant_a,"source-stream-a","a"),(tenant_b,"source-stream-b","b")):
                conn.execute(
                    "INSERT INTO customer_knowledge_sources (source_id,tenant_id,source_name,source_type,content_sha256) VALUES (?,?,?,?,?)",
                    (source_id,tenant_id,f"{marker}.csv","supplier_catalogue",marker*64),
                )
            rows=[(
                f"a-stream-item-{number:05d}",tenant_a,"source-stream-a",number+1,
                f"Catalogue fixture {number:05d}",f"stream-ref-{number:05d}",Json([1.0,0.0]),model,
            ) for number in range(knowledge.MAX_TENANT_SEMANTIC_INDEX)]
            rows.append((
                "zz-stream-target",tenant_a,"source-stream-a",knowledge.MAX_TENANT_SEMANTIC_INDEX+1,
                "Catalogue entry 20001","stream-target",Json([0.0,1.0]),model,
            ))
            rows.append((
                "zz-other-tenant-perfect-match",tenant_b,"source-stream-b",1,
                "Other tenant private candidate","other-private",Json([0.0,1.0]),model,
            ))
            conn.executemany(
                """INSERT INTO customer_knowledge_items
                   (item_id,tenant_id,source_id,source_row,kind,designation,unit,price_ht,currency,
                    specifications,external_key,row_sha256,embedding_json,embedding_model)
                   VALUES (?,?,?,?,'supplier_catalogue',?,'u',10,'MAD','{}'::jsonb,?,?,?,?)""",
                [(item_id,org,source_id,row_number,designation,"key-"+item_id,"hash-"+item_id,vector,embedding_model)
                 for item_id,org,source_id,row_number,designation,external_ref,vector,embedding_model in rows],
            )
        monkeypatch.setattr(knowledge,"build_embedding_provider",lambda:(lambda _query:[0.0,1.0],model))
        matches=knowledge.match_items(tenant_a,"unmatched ceramic firefighting fixture",limit=5)
        assert matches and matches[0]["item_id"]=="zz-stream-target"
        assert all("other-tenant" not in item["item_id"] for item in matches)
        assert matches[0]["semantic_search_limited"] is False
    finally:
        with knowledge._semantic_index_lock:
            for cache_key in list(knowledge._semantic_index_cache):
                if cache_key[0] in {tenant_a,tenant_b}:
                    knowledge._semantic_index_cache.pop(cache_key,None)
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)",(tenant_a,tenant_b))


def test_customer_tabular_csv_maps_real_fields_and_preserves_source_row():
    content = (
        "SKU;Description;UoM;Unit price excl tax;Currency;Technical specs\n"
        'PPR25;Tube PPR DN25;m;12.50;MAD;{"material":"PPR"}\n'
    ).encode()
    rows, errors = parse_tabular(
        "catalogue.csv", content, kind="supplier_catalogue",
        field_map={"external_ref": "SKU", "designation": "Description", "unit": "UoM", "price_ht": "Unit price excl tax", "currency": "Currency", "specifications": "Technical specs"},
    )
    assert errors == []
    assert rows[0]["source_row"] == 2
    assert str(rows[0]["price_ht"]) == "12.50"
    assert rows[0]["specifications"] == {"material": "PPR"}


def test_customer_tabular_preview_suggests_and_applies_explicit_mapping(monkeypatch):
    import json
    from fastapi import FastAPI
    from app.api import customer_knowledge as api
    import app.customer_knowledge as knowledge

    tenant_id, key = knowledge.new_tenant("Column mapping preview test")
    monkeypatch.setattr(knowledge, "_embed_in_batches", lambda _texts: ([], None))
    app = FastAPI()
    app.include_router(api.router, prefix="/api/v1/customer-knowledge")
    client = TestClient(app)
    content = b"SKU;Libelle ouvrage;Unite;PU HT;Devise\nA-1;Tube acier DN25;m;42.5;MAD\n"
    try:
        preview = client.post(
            "/api/v1/customer-knowledge/imports/tabular/preview",
            headers={"X-Customer-Key": key},
            data={"kind": "supplier_catalogue"},
            files={"file": ("catalogue.csv", content, "text/csv")},
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["suggested_mapping"] == {"external_ref": "SKU", "unit": "Unite", "price_ht": "PU HT", "currency": "Devise"}
        assert data["row_count"] == 1
        assert data["sample_rows"] == [["A-1", "Tube acier DN25", "m", "42.5", "MAD"]]

        imported = client.post(
            "/api/v1/customer-knowledge/imports/tabular",
            headers={"X-Customer-Key": key},
            data={"kind": "supplier_catalogue", "field_map": json.dumps({
                "external_ref": "SKU", "designation": "Libelle ouvrage", "unit": "Unite",
                "price_ht": "PU HT", "currency": "Devise",
            })},
            files={"file": ("catalogue.csv", content, "text/csv")},
        )
        assert imported.status_code == 200, imported.text
        assert imported.json()["rows_imported"] == 1
        item = client.get("/api/v1/customer-knowledge/items", headers={"X-Customer-Key": key}).json()["items"][0]
        assert item["designation"] == "Tube acier DN25" and item["price_ht"] == 42.5

        unauthorized = client.post(
            "/api/v1/customer-knowledge/imports/tabular/preview",
            data={"kind": "supplier_catalogue"},
            files={"file": ("catalogue.csv", content, "text/csv")},
        )
        assert unauthorized.status_code == 401
    finally:
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id=?", (tenant_id,))


def test_customer_tabular_rejects_unpriced_work_and_invalid_currency():
    data = "Désignation;Unité;Prix unitaire HT;Devise\nPose pompe;u;;MAD\nTube;m;10;?\n".encode()
    rows, errors = parse_tabular("rates.csv", data, kind="installed_work_rate")
    assert rows == []
    assert [error["row"] for error in errors] == [2, 3]


def test_negotiated_discount_keeps_list_and_effective_ht_price_separate():
    data = "Désignation;Unité;Prix unitaire HT;Remise %;Devise\nTube PPR DN25;m;100;12.5;MAD\n".encode()
    rows, errors = parse_tabular("discount.csv", data, kind="supplier_catalogue")
    assert errors == []
    assert rows[0]["list_price_ht"] == 100
    assert rows[0]["discount_pct"] == 12.5
    assert rows[0]["effective_price_ht"] == 87.5


def test_customer_tabular_excel_requires_one_sheet():
    workbook = Workbook()
    workbook.active.append(["Désignation", "Unité", "Prix unitaire HT", "Devise"])
    workbook.active.append(["Tube PPR DN25", "m", 12.5, "MAD"])
    stream = io.BytesIO()
    workbook.save(stream)
    rows, errors = parse_tabular("rates.xlsx", stream.getvalue(), kind="supplier_catalogue")
    assert len(rows) == 1 and errors == []
    workbook.create_sheet("Second")
    stream = io.BytesIO()
    workbook.save(stream)
    with pytest.raises(ValueError, match="one worksheet"):
        parse_tabular("rates.xlsx", stream.getvalue(), kind="supplier_catalogue")


def test_customer_mode_blocks_legacy_api_without_changing_local_default(monkeypatch):
    import dataclasses
    from app import main

    monkeypatch.setattr(main, "settings", dataclasses.replace(
        main.settings, customer_mode=True, customer_ui_origins=("http://127.0.0.1:38502",),
    ))
    from fastapi.middleware.cors import CORSMiddleware
    main.app.add_middleware(CORSMiddleware, allow_origins=list(main.settings.customer_ui_origins), allow_methods=["*"], allow_headers=["*"])
    client = TestClient(main.app)
    blocked = client.get("/api/v1/projects/")
    assert blocked.status_code == 404
    assert "Legacy global API" in blocked.json()["detail"]
    for path in (
        "/api/v1/files/", "/api/v1/imports/", "/api/v1/documents/",
        "/api/v1/fournisseurs/", "/api/v1/devis/", "/api/v1/search/products?query=tube",
        "/api/v1/pricing/regional-benchmarks", "/api/v1/analytics/stats",
        "/api/v1/chat/recommendations", "/api/v1/quality/summary",
    ):
        response = client.get(path)
        assert response.status_code == 404, f"legacy route escaped customer-mode guard: {path}"
    for path in ("/docs", "/redoc", "/openapi.json", "/metrics"):
        assert client.get(path).status_code == 404


def test_local_customer_workspace_cors_allows_cookie_credentials_only_from_listed_origins(monkeypatch):
    from fastapi import FastAPI
    from fastapi.middleware.cors import CORSMiddleware
    from app.config import settings

    app = FastAPI()
    app.add_middleware(
        CORSMiddleware, allow_origins=list(settings.customer_ui_origins), allow_credentials=True,
        allow_methods=["*"], allow_headers=["*"],
    )
    client = TestClient(app)
    preflight_headers = {
        "Origin": "http://localhost:38502",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    allowed = client.options("/api/v1/customer-knowledge/auth/session", headers=preflight_headers)
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:38502"
    assert allowed.headers["access-control-allow-credentials"] == "true"

    blocked = client.options(
        "/api/v1/customer-knowledge/auth/session",
        headers={**preflight_headers, "Origin": "https://untrusted.example"},
    )
    assert "access-control-allow-origin" not in blocked.headers
    key_preflight = client.options("/api/v1/customer-knowledge/items", headers={
        "Origin": "http://127.0.0.1:38502", "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "x-customer-key",
    })
    assert key_preflight.status_code == 200
    assert key_preflight.headers["access-control-allow-origin"] == "http://127.0.0.1:38502"
    from app.config import _env_origins, _validate_customer_ui_origins
    monkeypatch.setenv("CUSTOMER_UI_ORIGINS", "*")
    with pytest.raises(ValueError, match="wildcard CORS is not allowed"):
        _env_origins("CUSTOMER_UI_ORIGINS", ())
    with pytest.raises(ValueError, match="HTTPS outside loopback"):
        _validate_customer_ui_origins(("http://customer.example",), customer_mode=True)
    _validate_customer_ui_origins(("http://localhost:38502", "https://customer.example"), customer_mode=True)
    monkeypatch.setenv("CUSTOMER_UI_ORIGINS", "https://user@customer.example")
    with pytest.raises(ValueError, match="Invalid browser origin"):
        _env_origins("CUSTOMER_UI_ORIGINS", ())


def test_customer_mode_blocks_every_registered_legacy_route_and_method(monkeypatch):
    import dataclasses
    import re
    from app import main

    monkeypatch.setattr(main, "settings", dataclasses.replace(
        main.settings, customer_mode=True, customer_ui_origins=("http://127.0.0.1:38502",),
    ))
    # Newer FastAPI versions defer included routers instead of flattening
    # their APIRoutes into app.routes. OpenAPI is the stable route inventory
    # across both eager and deferred router implementations.
    legacy_routes = [
        (path, method.upper())
        for path, operations in main.app.openapi()["paths"].items()
        if path.startswith("/api/v1/") and not path.startswith("/api/v1/customer-knowledge/")
        for method in operations
        if method.lower() in {"get", "post", "put", "patch", "delete", "options", "head", "trace"}
    ]
    assert len(legacy_routes) >= 50, "route inventory unexpectedly shrank; review the customer-mode gate"
    client = TestClient(main.app)
    escaped = []
    for path, method in legacy_routes:
        concrete_path = re.sub(r"\{[^}:]+(?::[^}]+)?\}", "1", path)
        response = client.request(method, concrete_path)
        if response.status_code != 404:
            escaped.append((method, path, response.status_code))
    assert not escaped, f"legacy routes escaped customer-mode guard: {escaped}"


def test_customer_mode_unregisters_and_rejects_legacy_global_worker_tasks(monkeypatch):
    import asyncio
    import dataclasses
    from app import tasks, worker
    from app.worker_entrypoint import worker_command

    assert worker.configured_worker_functions(False) == [
        tasks.import_fournisseur, tasks.import_devise, tasks.process_pipeline_job,
        worker.sync_saved_customer_connector,
    ]
    assert worker.configured_worker_functions(True) == [worker.sync_saved_customer_connector]
    assert worker_command(True) == [__import__("sys").executable, "-m", "arq", "app.worker.WorkerSettings"]
    assert worker_command(False)[1:] == ["-m", "arq", "app.worker.WorkerSettings"]
    monkeypatch.setattr(tasks, "settings", dataclasses.replace(tasks.settings, customer_mode=True))
    for task in (tasks.import_fournisseur, tasks.import_devise, tasks.process_pipeline_job):
        with pytest.raises(RuntimeError, match="disabled in customer mode"):
            asyncio.run(task({}, "legacy-job"))


def test_connector_scheduler_enqueues_only_claimed_tenant_syncs(monkeypatch):
    import asyncio
    from app import customer_connector_tasks, worker

    claimed = [{"tenant_id": "tenant-a", "connector_key": "rest-main", "connector_type": "rest",
                "updated_at": "2026-12-11T10:00:00+00:00"}]
    monkeypatch.setattr(customer_connector_tasks.kb, "claim_due_connector_syncs", lambda *, limit: claimed)

    class Redis:
        def __init__(self):
            self.jobs = []

        async def enqueue_job(self, *args, **kwargs):
            self.jobs.append((args, kwargs))
            return object()

    redis = Redis()
    result = asyncio.run(customer_connector_tasks.enqueue_due_customer_connector_syncs({"redis": redis}))
    assert result == {"claimed": 1, "queued": 1}
    assert redis.jobs[0][0] == ("sync_saved_customer_connector", "tenant-a", "rest", "rest-main")
    assert redis.jobs[0][1]["_job_id"].startswith("customer-sync-")
    assert any(job.coroutine is customer_connector_tasks.enqueue_due_customer_connector_syncs for job in worker.WorkerSettings.cron_jobs)


def test_odoo_connector_reads_vendor_rates_without_writes_or_credential_persistence(monkeypatch):
    from app.connectors.odoo_readonly import OdooReadOnlyConnector, validated_base_url

    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "odoo.example.test")
    assert validated_base_url("https://odoo.example.test") == "https://odoo.example.test"
    with pytest.raises(ValueError, match="allowlisted"):
        validated_base_url("https://other.example.test")
    with pytest.raises(ValueError, match="HTTPS"):
        validated_base_url("http://odoo.example.test")

    class Common:
        def authenticate(self, db, user, key, opts):
            assert (db, user, key, opts) == ("tenant-db", "reader", "secret-test-key", {})
            return 12

    class Models:
        calls = []
        domains = []

        def execute_kw(self, db, uid, key, model, method, args, options):
            assert (db, uid, key) == ("tenant-db", 12, "secret-test-key")
            self.calls.append((model, method))
            if method == "search_read":
                self.domains.append((args[0], options))
            if model == "product.supplierinfo":
                return [{"id": 4, "product_tmpl_id": [7, "Tube PPR"], "partner_id": [9, "Private supplier"], "price": 12.5, "currency_id": [1, "MAD"], "min_qty": 1, "date_end": "2027-01-01", "write_date": "2026-12-10 12:00:00"}]
            if method == "read":
                return [{"id": 7, "name": "Tube PPR DN25", "default_code": "PPR25", "uom_id": [1, "m"]}]
            return [{"id": 7}]

    models = Models()
    connector = OdooReadOnlyConnector("https://odoo.example.test", "tenant-db", "reader", "secret-test-key", common=Common(), models=models)
    assert connector.test_connection()["read_only"] is True
    rates, cursor = connector.fetch_vendor_prices(modified_after="2026-12-09 00:00:00")
    assert len(rates) == 1 and rates[0]["Prix unitaire HT"] == 12.5
    assert rates[0]["Fournisseur"] == "Private supplier"
    assert cursor == '{"write_date": "2026-12-10 12:00:00", "id": 4}'
    assert set(models.calls) == {("product.template", "search_read"), ("product.template", "read"), ("product.supplierinfo", "search_read")}
    connector.fetch_vendor_prices(cursor='{"write_date": "2026-12-10 12:00:00", "id": 4}')
    compound_domain, search_options = models.domains[-1]
    assert compound_domain == ["|", ["write_date", ">", "2026-12-10 12:00:00"], "&", ["write_date", "=", "2026-12-10 12:00:00"], ["id", ">", 4]]
    assert search_options["order"] == "write_date asc, id asc"
    legacy_cursor = '{"write_date":"2026-12-10 12:00:00","id":4}'
    assert connector._decode_sync_cursor(legacy_cursor) == {"vendor_prices": legacy_cursor}
    assert connector._decode_sync_cursor('{"products":"p1","purchase_history":"h1","vendor_prices":"v1"}') == {
        "products": "p1", "purchase_history": "h1", "vendor_prices": "v1",
    }


def test_odoo_connector_reads_product_attributes_and_confirmed_purchase_history(monkeypatch):
    import json
    from app.connectors.odoo_readonly import OdooReadOnlyConnector

    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "odoo.example.test")

    class Models:
        def execute_kw(self, _db, _uid, _key, model, method, args, options):
            if model == "product.template" and method == "search_read":
                return [{"id": 7, "name": "Tube PPR DN25", "default_code": "PPR25", "uom_id": [1, "m"],
                         "attribute_line_ids": [21], "description_sale": "PN20", "write_date": "2026-12-10 10:00:00"}]
            if model == "product.template.attribute.line":
                return [{"id": 21, "attribute_id": [4, "Pression"], "value_ids": [31]}]
            if model == "product.attribute.value":
                return [{"id": 31, "name": "20 bar"}]
            if model == "purchase.order.line":
                assert args[0][0] == ["order_id.state", "in", ["purchase", "done"]]
                return [{"id": 44, "product_id": [7, "Tube PPR DN25"], "product_qty": 60,
                         "product_uom": [1, "m"], "price_unit": 12.5, "currency_id": [1, "MAD"],
                         "partner_id": [9, "Supplier SARL"], "order_id": [55, "PO/2026/55"],
                         "write_date": "2026-12-10 11:00:00", "qty_received": 60, "qty_invoiced": 60}]
            if model == "purchase.order":
                return [{"id": 55, "name": "PO/2026/55", "date_order": "2026-12-01", "state": "purchase"}]
            raise AssertionError((model, method, args, options))

    connector = OdooReadOnlyConnector("https://odoo.example.test", "db", "reader", "secret", models=Models())
    connector._uid = 12
    products, product_cursor = connector.fetch_products(limit=100)
    assert products[0]["Référence"] == "PPR25" and products[0]["Unité"] == "m"
    assert json.loads(products[0]["Spécifications"]) == {
        "technical_attributes": {"Pression": ["20 bar"]}, "sales_description": "PN20",
    }
    history, history_cursor = connector.fetch_purchase_history(limit=100)
    assert history[0]["Référence"] == "ODOO-PO-LINE-44"
    assert history[0]["Quantité"] == 60 and history[0]["Prix unitaire HT"] == 12.5
    assert json.loads(history[0]["Spécifications"])["purchase_order"] == "PO/2026/55"
    assert product_cursor and history_cursor and product_cursor != history_cursor


def test_odoo_connector_retries_transient_rpc_read(monkeypatch):
    import xmlrpc.client
    from app.connectors.odoo_readonly import OdooReadOnlyConnector

    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "odoo.example.test")
    sleeps = []
    monkeypatch.setattr("app.connectors.common.time.sleep", sleeps.append)
    connector = OdooReadOnlyConnector("https://odoo.example.test", "db", "reader", "ephemeral", models=object())
    calls = []

    def operation():
        calls.append(1)
        if len(calls) == 1:
            raise xmlrpc.client.ProtocolError("https://odoo.example.test", 503, "temporary", {})
        return ["ok"]

    assert connector._read_rpc(operation) == ["ok"]
    assert len(calls) == 2 and sleeps == [0.25]


def test_odoo_purchase_history_updates_by_source_line_without_duplicate(monkeypatch):
    from app.customer_knowledge import new_tenant, import_tabular, get_connection
    import app.customer_knowledge as knowledge

    tenant_id, _key = new_tenant("Odoo purchase history idempotency")
    monkeypatch.setattr(knowledge, "_embed_in_batches", lambda _texts: ([], None))
    source = "https://odoo.example.test"
    try:
        for price in (12.5, 13.0):
            csv_data = (
                "Référence,Désignation,Unité,Quantité,Prix unitaire HT,Devise,Fournisseur\n"
                f"ODOO-PO-LINE-44,Tube PPR DN25,m,60,{price},MAD,Supplier SARL\n"
            ).encode()
            result = import_tabular(
                tenant_id, "odoo-purchase-history.csv", csv_data, kind="historical_quote",
                source_url=source, connector_type="odoo",
            )
            assert result["rows_imported"] == 1
        with get_connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS count, MAX(price_ht) AS price FROM customer_knowledge_items WHERE tenant_id=? AND kind='historical_quote' AND external_ref='ODOO-PO-LINE-44'",
                (tenant_id,),
            ).fetchone()
            assert int(row["count"]) == 1 and float(row["price"]) == 13.0
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id=?", (tenant_id,))


def test_external_connector_record_identity_prevents_duplicate_imports_across_changed_payloads(monkeypatch):
    from app.customer_knowledge import new_tenant, import_tabular, get_connection
    import app.customer_knowledge as knowledge

    tenant_id, _key = new_tenant("External connector stable identity")
    monkeypatch.setattr(knowledge, "_embed_in_batches", lambda _texts: ([], None))
    source = "https://catalogue.example.test/items"
    try:
        for price in (10, 12):
            content = ("Référence,Désignation,Unité,Prix unitaire HT,Devise\n"
                       f"product-41,Tuyau PPR,m,{price},MAD\n").encode()
            imported = import_tabular(tenant_id, "rest-catalogue.csv", content, kind="historical_quote",
                                      source_url=source, connector_type="rest")
            assert imported["rows_imported"] == 1
        with get_connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS count,MAX(price_ht) AS price FROM customer_knowledge_items WHERE tenant_id=? AND kind='historical_quote' AND external_ref='product-41'", (tenant_id,)).fetchone()
            assert int(row["count"]) == 1 and float(row["price"]) == 12.0
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id=?", (tenant_id,))


def test_tenant_odoo_connector_api_uses_ephemeral_secret_and_persists_cursor(monkeypatch):
    from fastapi import FastAPI
    from app.api import customer_knowledge as api
    from app.customer_knowledge import new_tenant, get_connector_state, list_sync_runs, get_connection

    tenant_id, key = new_tenant("Odoo API integration tenant")
    other_tenant, _other_key = new_tenant("Odoo API isolation tenant")
    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "odoo.example.test")

    class FakeOdoo:
        def __init__(self, base_url, database, username, password):
            assert (base_url, database, username, password) == (
                "https://odoo.example.test", "tenant-db", "reader", "test-ephemeral-key",
            )
            self.base_url = base_url

        def test_connection(self):
            return {"status": "connected", "read_only": True}

        def sync_customer_data(self, _tenant_id, *, cursor=None, limit=500, connector_key=None):
            assert connector_key == "odoo-main"
            assert cursor is None and limit == 100
            return {"status": "completed", "rows_imported": 2, "rows_seen": 2,
                    "stream_status": {"products": "completed", "vendor_prices": "no_changes", "purchase_history": "completed"},
                    "next_cursor": '{"products":"p1","purchase_history":"h1","vendor_prices":"v1"}'}

    monkeypatch.setattr("app.connectors.odoo_readonly.OdooReadOnlyConnector", FakeOdoo)
    app_instance = FastAPI()
    app_instance.include_router(api.router, prefix="/api/v1/customer-knowledge")
    client = TestClient(app_instance)
    headers = {"X-Customer-Key": key}
    payload = {"connector_key": "odoo-main", "base_url": "https://odoo.example.test",
               "database": "tenant-db", "username": "reader", "api_key": "test-ephemeral-key", "limit": 100}
    try:
        tested = client.post("/api/v1/customer-knowledge/connectors/odoo/test", headers=headers, json=payload)
        assert tested.status_code == 200 and tested.json() == {"connector_type": "odoo", "status": "connected", "read_only": True}
        synced = client.post("/api/v1/customer-knowledge/connectors/odoo/sync", headers=headers, json=payload)
        assert synced.status_code == 200 and "api_key" not in synced.text and "test-ephemeral-key" not in synced.text
        state = get_connector_state(tenant_id, "odoo-main")
        assert state["cursor_value"] == synced.json()["next_cursor"]
        assert get_connector_state(other_tenant, "odoo-main") is None
        runs = list_sync_runs(tenant_id)
        assert runs[0]["connector_type"] == "odoo" and runs[0]["connector_key"] == "odoo-main"
        assert runs[0]["cursor_out"] == synced.json()["next_cursor"]
        assert runs[0]["rows_imported"] == 2
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_id, other_tenant))


def test_connector_credentials_require_https_for_nonlocal_workspace():
    from fastapi import HTTPException, Request
    from app.api.customer_knowledge import _require_secure_connector_transport

    base_scope = {
        "type": "http", "scheme": "http", "server": ("customer.example.test", 80),
        "client": ("10.0.0.10", 1234), "method": "POST", "path": "/connectors/odoo/test",
        "query_string": b"", "headers": [(b"host", b"customer.example.test")],
    }
    with pytest.raises(HTTPException) as rejected:
        _require_secure_connector_transport(Request(base_scope))
    assert rejected.value.status_code == 400
    secure_scope = {**base_scope, "headers": [*base_scope["headers"], (b"x-forwarded-proto", b"https")]}
    _require_secure_connector_transport(Request(secure_scope))


def test_tenant_rest_and_sql_connector_routes_persist_cursors_without_credentials(monkeypatch):
    from fastapi import FastAPI
    from app.api import customer_knowledge as api
    from app.customer_knowledge import new_tenant, get_connector_state, list_sync_runs, get_connection

    tenant_id, key = new_tenant("REST SQL connector tenant")
    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "rest.example.test,sql.example.test:5432")

    class FakeRest:
        endpoint = "https://rest.example.test/products"

        def __init__(self, endpoint, token=None):
            assert endpoint == self.endpoint and token == "rest-secret-value"

        def test_connection(self):
            return {"status": "connected", "read_only": True, "sample_count": 1}

        def sync(self, _tenant, *, field_map, kind, cursor=None, cursor_parameter="modified_after", record_id_field="id", connector_key=None):
            assert connector_key == "rest-main"
            assert field_map == {"designation": "label"} and kind == "supplier_catalogue"
            assert cursor in {None, "rest-next"} and cursor_parameter == "modified_after" and record_id_field == "id"
            return {"status": "completed", "rows_seen": 1, "rows_imported": 1, "rows_rejected": 0, "next_cursor": "rest-next"}

    class FakeSql:
        source_url = "postgresql://sql.example.test:5432/customer/public.catalogue"

        def __init__(self, dsn, view, **kwargs):
            assert "secret-value" in dsn and view == "public.catalogue"

        def test_connection(self):
            return {"status": "connected", "read_only": True, "sample_count": 1}

        def sync(self, _tenant, *, kind, cursor=None, limit=500, connector_key=None):
            assert connector_key == "sql-main"
            assert kind == "supplier_catalogue" and cursor is None and limit == 100
            return {"status": "completed", "rows_seen": 1, "rows_imported": 1, "rows_rejected": 0, "next_cursor": '{"updated_at":"2026-12-10","id":7}'}

    monkeypatch.setattr("app.connectors.rest_readonly.RestReadOnlyConnector", FakeRest)
    monkeypatch.setattr("app.connectors.sql_readonly.SqlReadOnlyConnector", FakeSql)
    app_instance = FastAPI()
    app_instance.include_router(api.router, prefix="/api/v1/customer-knowledge")
    client = TestClient(app_instance)
    headers = {"X-Customer-Key": key}
    field_map = {"designation": "label"}
    rest = {"connector_key": "rest-main", "endpoint": "https://rest.example.test/products",
            "bearer_token": "rest-secret-value", "kind": "supplier_catalogue", "field_map": field_map}
    sql = {"connector_key": "sql-main", "dsn": "host=sql.example.test port=5432 dbname=customer sslmode=verify-full password=secret-value",
           "view": "public.catalogue", "updated_at_column": "updated_at", "primary_key_column": "id",
           "kind": "supplier_catalogue", "field_map": field_map, "limit": 100}
    try:
        for connector_type, payload, secret in (("rest", rest, "rest-secret-value"), ("sql", sql, "secret-value")):
            tested = client.post(f"/api/v1/customer-knowledge/connectors/{connector_type}/test", headers=headers, json=payload)
            assert tested.status_code == 200 and tested.json()["read_only"] is True
            synced = client.post(f"/api/v1/customer-knowledge/connectors/{connector_type}/sync", headers=headers, json=payload)
            assert synced.status_code == 200 and secret not in synced.text
            state = get_connector_state(tenant_id, payload["connector_key"])
            assert state["connector_type"] == connector_type and state["cursor_value"] == synced.json()["next_cursor"]
            assert secret not in state["source_url"]
        rest_resumed = client.post("/api/v1/customer-knowledge/connectors/rest/sync", headers=headers, json=rest)
        assert rest_resumed.status_code == 200 and rest_resumed.json()["next_cursor"] == "rest-next"
        changed_map = {**rest, "field_map": {"designation": "name"}}
        rejected = client.post("/api/v1/customer-knowledge/connectors/rest/sync", headers=headers, json=changed_map)
        assert rejected.status_code == 409
        assert "field map changed" in rejected.json()["detail"]
        runs = list_sync_runs(tenant_id)
        assert {run["connector_type"] for run in runs[:2]} == {"rest", "sql"}
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id=?", (tenant_id,))


def test_connector_credentials_are_explicitly_saved_encrypted_and_sync_remains_tenant_scoped(monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi import FastAPI
    from app.api import customer_knowledge as api
    from app.db_unified import init_db_unified
    from app.customer_knowledge import (
        new_tenant, get_connector_credentials, list_connector_credentials, delete_connector_credentials, get_connection,
    )

    init_db_unified()
    monkeypatch.setenv("CUSTOMER_CONNECTOR_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "odoo.example.test")
    tenant_id, key = new_tenant("Encrypted Odoo connector owner")
    other_tenant, _other_key = new_tenant("Encrypted Odoo connector neighbor")

    class FakeOdoo:
        def __init__(self, base_url, database, username, password):
            assert (base_url,database,username,password)==("https://odoo.example.test","customer-db","readonly","connector-test-secret")
            self.base_url=base_url
        def test_connection(self):
            return {"status":"connected","read_only":True}
        def sync_customer_data(self,_tenant,*,cursor=None,limit=500,connector_key=None):
            assert connector_key == "odoo-main"
            assert cursor is None and limit==25
            return {"status":"completed","rows_seen":1,"rows_imported":1,"rows_rejected":0,"next_cursor":"odoo-v2"}

    monkeypatch.setattr("app.connectors.odoo_readonly.OdooReadOnlyConnector",FakeOdoo)
    app_instance=FastAPI(); app_instance.include_router(api.router,prefix="/api/v1/customer-knowledge")
    client=TestClient(app_instance); headers={"X-Customer-Key":key}
    payload={"connector_key":"odoo-main","base_url":"https://odoo.example.test","database":"customer-db",
             "username":"readonly","api_key":"connector-test-secret","limit":25}
    try:
        saved=client.post("/api/v1/customer-knowledge/connectors/odoo/odoo-main/credentials",headers=headers,json=payload)
        assert saved.status_code==200 and saved.json()["credentials_saved"] is True
        assert "connector-test-secret" not in saved.text
        stored=get_connector_credentials(tenant_id,"odoo-main",connector_type="odoo")
        assert stored["api_key"]=="connector-test-secret"
        assert get_connector_credentials(other_tenant,"odoo-main",connector_type="odoo") is None
        with get_connection() as conn:
            ciphertext=conn.execute("SELECT ciphertext FROM customer_connector_secrets WHERE tenant_id=?",(tenant_id,)).fetchone()["ciphertext"]
            conn.execute("INSERT INTO customer_connector_secrets (tenant_id,connector_key,connector_type,ciphertext,created_by) VALUES (?,?,?,?,?)",
                         (other_tenant,"odoo-main","odoo",ciphertext,"copied-row-test"))
        assert b"connector-test-secret" not in bytes(ciphertext)
        with pytest.raises(RuntimeError,match="cannot be decrypted|configuration is invalid"):
            get_connector_credentials(other_tenant,"odoo-main",connector_type="odoo")
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_connector_secrets WHERE tenant_id=? AND connector_key=?",(other_tenant,"odoo-main"))
        listed=client.get("/api/v1/customer-knowledge/connectors/credentials",headers=headers)
        assert listed.status_code==200 and listed.json()["items"][0]["connector_key"]=="odoo-main"
        assert "connector-test-secret" not in listed.text and "ciphertext" not in listed.text
        synced=client.post("/api/v1/customer-knowledge/connectors/odoo/odoo-main/sync-saved",headers=headers)
        assert synced.status_code==200 and synced.json()["next_cursor"]=="odoo-v2"
        assert "connector-test-secret" not in synced.text
        assert delete_connector_credentials(tenant_id,"odoo-main",connector_type="odoo") is True
        assert list_connector_credentials(tenant_id)==[]
        monkeypatch.delenv("CUSTOMER_CONNECTOR_ENCRYPTION_KEY")
        unavailable=client.post("/api/v1/customer-knowledge/connectors/odoo/odoo-main/credentials",headers=headers,json=payload)
        assert unavailable.status_code==503 and "connector-test-secret" not in unavailable.text
        assert list_connector_credentials(tenant_id)==[]
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)",(tenant_id,other_tenant))


def test_saved_rest_and_sql_credentials_can_sync_and_delete_without_secret_echo(monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi import FastAPI
    from app.api import customer_knowledge as api
    from app.db_unified import init_db_unified
    from app.customer_knowledge import new_tenant, get_connection, claim_due_connector_syncs

    init_db_unified()
    monkeypatch.setenv("CUSTOMER_CONNECTOR_ENCRYPTION_KEY",Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST","rest.example.test,sql.example.test:5432")
    tenant_id,key=new_tenant("Saved REST and SQL connection tenant")
    class FakeRest:
        endpoint="https://rest.example.test/products"
        def __init__(self,endpoint,token=None):
            assert endpoint==self.endpoint and token=="rest-vault-secret"
        def test_connection(self): return {"status":"connected","read_only":True,"sample_count":1}
        def sync(self,_tenant,*,field_map,kind,cursor=None,cursor_parameter="modified_after",record_id_field="id",connector_key=None):
            assert connector_key == "rest-vault"
            assert field_map=={"designation":"label"} and kind=="supplier_catalogue"
            assert cursor in {None,"rest-vault-cursor"} and cursor_parameter=="cursor" and record_id_field=="uid"
            return {"status":"completed","rows_seen":1,"rows_imported":1,"rows_rejected":0,"next_cursor":"rest-vault-cursor"}
    class FakeSql:
        source_url="postgresql://sql.example.test:5432/customer/public.catalogue"
        def __init__(self,dsn,view,**kwargs):
            assert dsn=="host=sql.example.test port=5432 dbname=customer sslmode=verify-full password=sql-vault-secret"
            assert view=="public.catalogue"
        def test_connection(self): return {"status":"connected","read_only":True,"sample_count":1}
        def sync(self,_tenant,*,kind,cursor=None,limit=500,connector_key=None):
            assert connector_key == "sql-vault"
            assert kind=="supplier_catalogue" and cursor is None and limit==25
            return {"status":"completed","rows_seen":1,"rows_imported":1,"rows_rejected":0,"next_cursor":"sql-vault-cursor"}
    monkeypatch.setattr("app.connectors.rest_readonly.RestReadOnlyConnector",FakeRest)
    monkeypatch.setattr("app.connectors.sql_readonly.SqlReadOnlyConnector",FakeSql)
    app_instance=FastAPI(); app_instance.include_router(api.router,prefix="/api/v1/customer-knowledge")
    client=TestClient(app_instance); headers={"X-Customer-Key":key}
    rest={"connector_key":"rest-vault","endpoint":"https://rest.example.test/products","bearer_token":"rest-vault-secret",
          "kind":"supplier_catalogue","field_map":{"designation":"label"},"cursor_parameter":"cursor","record_id_field":"uid"}
    dsn="host=sql.example.test port=5432 dbname=customer sslmode=verify-full password=sql-vault-secret"
    sql={"connector_key":"sql-vault","dsn":dsn,"view":"public.catalogue","updated_at_column":"updated_at",
         "primary_key_column":"id","kind":"supplier_catalogue","field_map":{"designation":"label"},"limit":25}
    try:
        for kind,payload,secret,cursor in (("rest",rest,"rest-vault-secret","rest-vault-cursor"),("sql",sql,"sql-vault-secret","sql-vault-cursor")):
            saved=client.post(f"/api/v1/customer-knowledge/connectors/{kind}/{payload['connector_key']}/credentials",headers=headers,json=payload)
            assert saved.status_code==200 and secret not in saved.text
            synced=client.post(f"/api/v1/customer-knowledge/connectors/{kind}/{payload['connector_key']}/sync-saved",headers=headers)
            assert synced.status_code==200 and synced.json()["next_cursor"]==cursor and secret not in synced.text
            if kind == "rest":
                scheduled=client.put(f"/api/v1/customer-knowledge/connectors/rest/{payload['connector_key']}/schedule",headers=headers,json={"interval_minutes":15})
                assert scheduled.status_code==200 and scheduled.json()["auto_sync_minutes"]==15
                assert any(row["connector_key"]==payload["connector_key"] and row["auto_sync_minutes"]==15
                           for row in client.get("/api/v1/customer-knowledge/connectors/credentials",headers=headers).json()["items"])
                with get_connection() as conn:
                    conn.execute("UPDATE customer_connector_states SET updated_at=NOW()-(20 * INTERVAL '1 minute') WHERE tenant_id=? AND connector_key=?",(tenant_id,payload["connector_key"]))
                claimed=claim_due_connector_syncs(limit=50)
                assert any(row["tenant_id"]==tenant_id and row["connector_key"]==payload["connector_key"] for row in claimed)
                assert not any(row["tenant_id"]==tenant_id and row["connector_key"]==payload["connector_key"] for row in claim_due_connector_syncs(limit=50))
                import asyncio
                from app.customer_connector_tasks import sync_saved_customer_connector
                background=asyncio.run(sync_saved_customer_connector({},tenant_id,"rest",payload["connector_key"]))
                assert background["status"]=="completed" and background["rows_imported"]==1
                disabled=client.put(f"/api/v1/customer-knowledge/connectors/rest/{payload['connector_key']}/schedule",headers=headers,json={"interval_minutes":None})
                assert disabled.status_code==200 and disabled.json()["auto_sync_minutes"] is None
            deleted=client.delete(f"/api/v1/customer-knowledge/connectors/{kind}/{payload['connector_key']}/credentials",headers=headers)
            assert deleted.status_code==204
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id=?",(tenant_id,))


def test_connector_source_trust_policy_auto_approves_only_valid_rows_and_revokes_policy_approvals(monkeypatch):
    from fastapi import FastAPI
    from app.api import customer_knowledge as api
    from app.db_unified import init_db_unified
    import app.customer_knowledge as knowledge

    init_db_unified()
    tenant_a,key_a=knowledge.new_tenant("Trust policy tenant A")
    tenant_b,key_b=knowledge.new_tenant("Trust policy tenant B")
    monkeypatch.setattr(knowledge,"_embed_in_batches",lambda _texts,**_kwargs:([],None))
    monkeypatch.setattr(knowledge,"build_embedding_provider",lambda:(None,None))
    knowledge.save_connector_state(tenant_a,connector_key="rest-prices",connector_type="rest",
        source_url="https://rest.example.test/prices",kind="supplier_catalogue",cursor="v1")
    app_instance=FastAPI(); app_instance.include_router(api.router,prefix="/api/v1/customer-knowledge")
    client=TestClient(app_instance); headers_a={"X-Customer-Key":key_a}; headers_b={"X-Customer-Key":key_b}
    csv_data=("Reference,Designation,Unit,Unit price excl tax,Currency,Valid until\n"
        "PPR-20,Tube PPR diamètre 20 mm,m,31,MAD,2099-12-31\n"
        "VALVE-20,Vanne sphérique DN20,u,80,MAD,2099-12-31\n"
        "SEAL-20,J oint plomberie,u,5,MAD,\n").encode()
    try:
        imported=knowledge.import_tabular(tenant_a,"rest-catalogue.csv",csv_data,kind="supplier_catalogue",
            source_url="https://rest.example.test/prices",connector_type="rest",connector_key="rest-prices")
        assert imported["rows_imported"]==3
        before={item["external_ref"]:item for item in knowledge.list_items(tenant_a)}
        assert all(before[ref]["approval_status"]=="pending" for ref in ("PPR-20","VALVE-20","SEAL-20"))
        manual=client.post(f"/api/v1/customer-knowledge/items/{before['PPR-20']['item_id']}/approve",headers=headers_a,
            json={"reason":"Estimator verified this item before the source trust decision."})
        assert manual.status_code==200
        manual_actor={item["external_ref"]:item for item in knowledge.list_items(tenant_a)}["PPR-20"]["approved_by"]
        trust=client.post("/api/v1/customer-knowledge/connectors/rest/rest-prices/trust-policy",headers=headers_a,
            json={"action":"trust","knowledge_kind":"supplier_catalogue","reason":"Authorized vendor feed verified against company purchase access."})
        assert trust.status_code==200 and trust.json()["affected_items"]==1, trust.text
        trust_actor=trust.json()["actor_id"]
        assert before["PPR-20"]["item_id"] in {item["item_id"] for item in knowledge.list_items(tenant_a)}
        approved={item["external_ref"]:item for item in knowledge.list_items(tenant_a)}
        assert approved["PPR-20"]["approval_status"]=="approved" and approved["PPR-20"]["approval_source"]=="manual"
        assert approved["PPR-20"]["approved_by"]==manual_actor
        assert approved["PPR-20"]["approval_reason"]=="Estimator verified this item before the source trust decision."
        assert approved["VALVE-20"]["approval_status"]=="approved" and approved["VALVE-20"]["approval_source"]=="source_policy"
        assert approved["VALVE-20"]["approved_by"]==trust_actor
        assert approved["SEAL-20"]["approval_status"]=="pending"
        refreshed_csv=("Reference,Designation,Unit,Unit price excl tax,Currency,Valid until\n"
            "PPR-20,Tube PPR diamètre 20 mm,m,31,MAD,2099-12-31\n"
            "VALVE-20,Vanne sphérique DN20,u,80,MAD,2099-12-31\n"
            "SEAL-20,J oint plomberie,u,5,MAD,\n"
            "CLIP-20,Clip plomberie,u,,,\n").encode()
        knowledge.import_tabular(tenant_a,"rest-refreshed-catalogue.csv",refreshed_csv,kind="supplier_catalogue",
            source_url="https://rest.example.test/prices",connector_type="rest",connector_key="rest-prices")
        refreshed={item["external_ref"]:item for item in knowledge.list_items(tenant_a)}
        assert refreshed["PPR-20"]["approval_status"]=="approved" and refreshed["PPR-20"]["approval_source"]=="manual"
        assert refreshed["PPR-20"]["approval_reason"]=="Estimator verified this item before the source trust decision."
        assert refreshed["VALVE-20"]["approval_status"]=="approved" and refreshed["VALVE-20"]["approval_source"]=="source_policy"
        future_csv=("Reference,Designation,Unit,Unit price excl tax,Currency,Valid until\n"
            "COUPLER-20,Coupler PPR DN20,u,12,MAD,2099-12-31\n").encode()
        knowledge.import_tabular(tenant_a,"rest-new-price.csv",future_csv,kind="supplier_catalogue",
            source_url="https://rest.example.test/prices",connector_type="rest",connector_key="rest-prices")
        future={item["external_ref"]:item for item in knowledge.list_items(tenant_a)}["COUPLER-20"]
        assert future["approval_status"]=="approved" and future["approval_source"]=="source_policy"
        revoke=client.post("/api/v1/customer-knowledge/connectors/rest/rest-prices/trust-policy",headers=headers_a,
            json={"action":"revoke","knowledge_kind":"supplier_catalogue","reason":"Supplier feed access is no longer approved."})
        assert revoke.status_code==200 and revoke.json()["affected_items"]==2
        after={item["external_ref"]:item for item in knowledge.list_items(tenant_a)}
        assert after["PPR-20"]["approval_status"]=="approved" and after["PPR-20"]["approval_source"]=="manual"
        assert after["VALVE-20"]["approval_status"]=="pending" and after["VALVE-20"]["approval_source"]=="none"
        assert after["COUPLER-20"]["approval_status"]=="pending"
        post_revoke_csv=("Reference,Designation,Unit,Unit price excl tax,Currency,Valid until\n"
            "COUPLER-20,Coupler PPR DN20,u,13,MAD,2099-12-31\n").encode()
        knowledge.import_tabular(tenant_a,"rest-price-after-revoke.csv",post_revoke_csv,kind="supplier_catalogue",
            source_url="https://rest.example.test/prices",connector_type="rest",connector_key="rest-prices")
        future_after_revoke={item["external_ref"]:item for item in knowledge.list_items(tenant_a)}["COUPLER-20"]
        assert future_after_revoke["approval_status"]=="pending" and future_after_revoke["approval_source"]=="none"
        denied=client.post("/api/v1/customer-knowledge/connectors/rest/rest-prices/trust-policy",headers=headers_b,
            json={"action":"trust","knowledge_kind":"supplier_catalogue","reason":"Must stay tenant isolated."})
        assert denied.status_code==404
        history=client.get("/api/v1/customer-knowledge/connectors/trust-policies",headers=headers_a)
        assert history.status_code==200 and [event["action"] for event in history.json()["items"][:2]]==["revoke","trust"]
    finally:
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)",(tenant_a,tenant_b))


def test_customer_knowledge_item_matching_and_dossiers_are_tenant_isolated(monkeypatch):
    from fastapi import FastAPI
    import app.customer_knowledge as knowledge
    from app.api import customer_knowledge as api

    tenant_a, key_a = knowledge.new_tenant("Tenant A isolation")
    tenant_b, key_b = knowledge.new_tenant("Tenant B isolation")
    monkeypatch.setattr(knowledge, "_embed_in_batches", lambda _texts: ([], None))
    monkeypatch.setattr(knowledge, "build_embedding_provider", lambda: (None, None))
    dataset = (
        "Référence,Désignation,Unité,Prix unitaire HT,Devise,Validité,Fournisseur\n"
        "ISO-PUMP-91,Pompe incendie privée modèle ISO-91,u,1250,MAD,2028-12-31,Fournisseur Tenant A\n"
    ).encode()
    dossier_a = knowledge.create_customer_dossier(tenant_a, "Tenant A dossier")
    try:
        knowledge.import_tabular(tenant_a, "tenant-a.csv", dataset, kind="supplier_catalogue")
        app_instance = FastAPI()
        app_instance.include_router(api.router, prefix="/api/v1/customer-knowledge")
        client = TestClient(app_instance)
        response_a = client.get("/api/v1/customer-knowledge/items", headers={"X-Customer-Key": key_a})
        response_b = client.get("/api/v1/customer-knowledge/items", headers={"X-Customer-Key": key_b})
        assert len(response_a.json()["items"]) == 1
        assert response_b.json()["items"] == []
        match_a = client.post("/api/v1/customer-knowledge/match", headers={"X-Customer-Key": key_a}, json={"designation": "Pompe incendie privée modèle ISO-91", "unit": "u"})
        match_b = client.post("/api/v1/customer-knowledge/match", headers={"X-Customer-Key": key_b}, json={"designation": "Pompe incendie privée modèle ISO-91", "unit": "u"})
        assert len(match_a.json()["items"]) == 1 and match_b.json()["items"] == []
        assert client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_a}", headers={"X-Customer-Key": key_a}).status_code == 200
        assert client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_a}", headers={"X-Customer-Key": key_b}).status_code == 404
    finally:
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_a, tenant_b))


def test_two_tenant_catalogue_to_estimate_and_export_uses_company_prices(monkeypatch):
    from fastapi import FastAPI
    import app.customer_knowledge as knowledge
    from app.api import customer_knowledge as api

    tenant_a, key_a = knowledge.new_tenant("Estimate isolation A")
    tenant_b, key_b = knowledge.new_tenant("Estimate isolation B")
    monkeypatch.setattr(knowledge, "_embed_in_batches", lambda _texts, **_kwargs: ([], None))
    monkeypatch.setattr(knowledge, "build_embedding_provider", lambda: (None, None))
    app_instance = FastAPI()
    app_instance.include_router(api.router, prefix="/api/v1/customer-knowledge")
    client = TestClient(app_instance)
    headers_by_tenant = {tenant_a: {"X-Customer-Key": key_a}, tenant_b: {"X-Customer-Key": key_b}}
    dossiers = {}
    try:
        for tenant_id, unit_price in ((tenant_a, 1200), (tenant_b, 1500)):
            headers = headers_by_tenant[tenant_id]
            catalogue = (
                "Reference,Designation,Unit,Unit price excl tax,Currency,Valid until,Supplier\n"
                f"PUMP-2K,Pompe centrifuge 2 kW,u,{unit_price},MAD,2099-12-31,Supplier {unit_price}\n"
            ).encode()
            imported = client.post(
                "/api/v1/customer-knowledge/imports/tabular", headers=headers,
                data={"kind": "supplier_catalogue"},
                files={"file": (f"tenant-{unit_price}.csv", catalogue, "text/csv")},
            )
            assert imported.status_code == 200, imported.text
            item_id = client.get("/api/v1/customer-knowledge/items", headers=headers).json()["items"][0]["item_id"]
            approved = client.post(
                f"/api/v1/customer-knowledge/items/{item_id}/approve", headers=headers,
                json={"reason": "Synthetic integration fixture; no commercial claim."},
            )
            assert approved.status_code == 200, approved.text

            created = client.post("/api/v1/customer-knowledge/dossiers", headers=headers, json={"name": "Estimate integration"})
            assert created.status_code == 200
            dossier_id = created.json()["dossier_id"]
            dossiers[tenant_id] = dossier_id
            tender_csv = "Designation,Unit,Quantity\nPompe centrifuge 2 kW,u,2\n".encode()
            uploaded = client.post(
                f"/api/v1/customer-knowledge/dossiers/{dossier_id}/documents", headers=headers,
                files={"file": ("DPGF.csv", tender_csv, "text/csv")},
            )
            assert uploaded.status_code == 200, uploaded.text

        estimate_a = client.get(f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_a]}/estimate", headers=headers_by_tenant[tenant_a])
        estimate_b = client.get(f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_b]}/estimate", headers=headers_by_tenant[tenant_b])
        assert estimate_a.status_code == estimate_b.status_code == 200
        line_a, line_b = estimate_a.json()["lines"][0], estimate_b.json()["lines"][0]
        assert (line_a["unit_price_ht"], line_a["total_ht"]) == (1200, 2400), line_a
        assert (line_b["unit_price_ht"], line_b["total_ht"]) == (1500, 3000)
        assert line_a["price_source"] == "tenant-1200.csv" and line_a["price_source_row"] == 2
        assert line_b["price_source"] == "tenant-1500.csv" and line_b["price_source_row"] == 2
        assert client.get(
            f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_a]}", headers=headers_by_tenant[tenant_b],
        ).status_code == 404

        for tenant_id, headers in headers_by_tenant.items():
            exported = client.get(f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_id]}/estimate.xlsx", headers=headers)
            assert exported.status_code == 200 and exported.content[:2] == b"PK"
            workbook = __import__("openpyxl").load_workbook(io.BytesIO(exported.content), read_only=True)
            assert workbook.active["G2"].value in {1200, 1500}
            assert workbook.active["H2"].value in {2400, 3000}
            workbook.close()
    finally:
        client.close()
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_a, tenant_b))


def test_estimate_snapshots_are_immutable_versioned_and_tenant_scoped(monkeypatch):
    from fastapi import FastAPI
    import app.customer_knowledge as knowledge
    from app.api import customer_knowledge as api

    tenant_a, key_a = knowledge.new_tenant("Snapshot isolation A", owner_name="Estimator A")
    tenant_b, key_b = knowledge.new_tenant("Snapshot isolation B", owner_name="Estimator B")
    monkeypatch.setattr(knowledge, "_embed_in_batches", lambda _texts, **_kwargs: ([], None))
    monkeypatch.setattr(knowledge, "build_embedding_provider", lambda: (None, None))
    app_instance = FastAPI()
    app_instance.include_router(api.router, prefix="/api/v1/customer-knowledge")
    client = TestClient(app_instance)
    headers_a = {"X-Customer-Key": key_a}
    headers_b = {"X-Customer-Key": key_b}
    dossiers = {}
    try:
        for tenant_id, headers, unit_price in (
            (tenant_a, headers_a, 1200), (tenant_b, headers_b, 1500),
        ):
            catalogue = (
                "Reference,Designation,Unit,Unit price excl tax,Currency,Valid until,Supplier\n"
                f"SNAP-PUMP,Pompe centrifuge 2 kW,u,{unit_price},MAD,2099-12-31,Supplier {unit_price}\n"
            ).encode()
            imported = client.post(
                "/api/v1/customer-knowledge/imports/tabular", headers=headers,
                data={"kind": "supplier_catalogue"},
                files={"file": (f"snapshot-{unit_price}.csv", catalogue, "text/csv")},
            )
            assert imported.status_code == 200, imported.text
            item_id = client.get("/api/v1/customer-knowledge/items", headers=headers).json()["items"][0]["item_id"]
            approved = client.post(
                f"/api/v1/customer-knowledge/items/{item_id}/approve", headers=headers,
                json={"reason": "Synthetic integration-only price fixture."},
            )
            assert approved.status_code == 200
            created = client.post(
                "/api/v1/customer-knowledge/dossiers", headers=headers,
                json={"name": "Snapshot integration dossier"},
            )
            assert created.status_code == 200
            dossier_id = created.json()["dossier_id"]
            dossiers[tenant_id] = dossier_id
            uploaded = client.post(
                f"/api/v1/customer-knowledge/dossiers/{dossier_id}/documents", headers=headers,
                files={"file": ("DPGF.csv", b"Designation,Unit,Quantity\nPompe centrifuge 2 kW,u,2\n", "text/csv")},
            )
            assert uploaded.status_code == 200, uploaded.text

        snapshots = {}
        for tenant_id, headers in ((tenant_a,headers_a),(tenant_b,headers_b)):
            dossier_id = dossiers[tenant_id]
            first = client.post(f"/api/v1/customer-knowledge/dossiers/{dossier_id}/estimate/snapshots", headers=headers)
            assert first.status_code == 201, first.text
            version_one = first.json()
            assert version_one["version"] == 1
            assert version_one["created_by_name"] in {"Estimator A", "Estimator B"}
            line = version_one["estimate"]["lines"][0]
            expected_price = 1200 if tenant_id == tenant_a else 1500
            assert (line["unit_price_ht"],line["total_ht"]) == (expected_price,expected_price * 2)
            assert line["price_source"] == f"snapshot-{expected_price}.csv"
            assert line["price_source_row"] == 2
            assert len(version_one["source_manifest"]) == 1
            assert len(version_one["source_manifest"][0]["source_sha256"]) == 64
            snapshots[tenant_id] = version_one

        line_key = snapshots[tenant_a]["estimate"]["lines"][0]["line_key"]
        corrected = client.post(
            f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_a]}/lines/{line_key}/corrections",
            headers=headers_a, json={"quantity": 3, "reason": "Estimator corrected the tender quantity."},
        )
        assert corrected.status_code == 200, corrected.text
        second = client.post(
            f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_a]}/estimate/snapshots",
            headers=headers_a,
        )
        assert second.status_code == 201 and second.json()["version"] == 2
        assert second.json()["estimate"]["lines"][0]["total_ht"] == 3600

        reread_first = client.get(
            f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_a]}/estimate/snapshots/1",
            headers=headers_a,
        )
        assert reread_first.status_code == 200
        assert reread_first.json()["estimate"]["lines"][0]["quantity"] == 2
        assert reread_first.json()["estimate"]["lines"][0]["total_ht"] == 2400
        versions = client.get(
            f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_a]}/estimate/snapshots",
            headers=headers_a,
        )
        assert [item["version"] for item in versions.json()["items"]] == [2,1]
        assert client.get(
            f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_a]}/estimate/snapshots/1",
            headers=headers_b,
        ).status_code == 404
        assert client.get(
            f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_a]}/estimate/snapshots",
            headers=headers_b,
        ).status_code == 404

        for version, expected_total in ((1,2400),(2,3600)):
            exported = client.get(
                f"/api/v1/customer-knowledge/dossiers/{dossiers[tenant_a]}/estimate/snapshots/{version}.xlsx",
                headers=headers_a,
            )
            assert exported.status_code == 200 and exported.content[:2] == b"PK"
            workbook = __import__("openpyxl").load_workbook(io.BytesIO(exported.content), read_only=True)
            assert workbook.active["H2"].value == expected_total
            workbook.close()
    finally:
        client.close()
        with knowledge.get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_a, tenant_b))




def test_rest_connector_requires_allowlist_and_only_gets_bounded_json(monkeypatch):
    import json
    from app.connectors.rest_readonly import RestReadOnlyConnector

    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "api.example.test")

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self, _limit):
            return json.dumps({"items": [{"description": "Tube PPR DN25", "unit": "m"}], "next_cursor": "2026-12-10"}).encode()

    class Opener:
        def open(self, request, timeout):
            assert request.get_method() == "GET" and timeout == 10
            assert request.get_header("Authorization") == "Bearer test-secret"
            return Response()

    connector = RestReadOnlyConnector("https://api.example.test/products", "test-secret", opener=Opener())
    records, cursor = connector.fetch()
    assert records[0]["description"] == "Tube PPR DN25" and cursor == "2026-12-10"
    with pytest.raises(ValueError, match="allowlisted"):
        RestReadOnlyConnector("https://unapproved.example.test/products")


def test_rest_connector_replays_opaque_incremental_cursor_using_configured_query_parameter(monkeypatch):
    import json
    from urllib.parse import parse_qs, urlparse
    from app.connectors.rest_readonly import RestReadOnlyConnector

    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "api.example.test")

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def read(self, _limit):
            return json.dumps({"items": [], "next_cursor": None}).encode()

    class Opener:
        def open(self, request, timeout):
            parsed = urlparse(request.full_url)
            assert parsed.path == "/products"
            assert parse_qs(parsed.query) == {"cursor": ["opaque page/token + 2"]}
            return Response()

    connector = RestReadOnlyConnector("https://api.example.test/products", opener=Opener())
    records, next_cursor = connector.fetch(cursor="opaque page/token + 2", cursor_parameter="cursor")
    assert records == [] and next_cursor is None
    with pytest.raises(ValueError, match="simple query parameter"):
        connector.fetch(cursor="token", cursor_parameter="cursor&include=secrets")


def test_rest_connector_uses_stable_record_id_when_external_reference_is_not_mapped(monkeypatch):
    import json
    from app.connectors import rest_readonly
    from app.connectors.rest_readonly import RestReadOnlyConnector

    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "api.example.test")
    captured = []

    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *_args): pass
        def read(self, _limit):
            return json.dumps({"items": [{"id": 41, "description": "PPR pipe", "unit": "m"}], "next_cursor": "p2"}).encode()

    class Opener:
        def open(self, _request, timeout):
            assert timeout == 10
            return Response()

    monkeypatch.setattr(rest_readonly, "import_mapped_records", lambda *args, **kwargs: captured.append((args, kwargs)) or {"status": "completed"})
    connector = RestReadOnlyConnector("https://api.example.test/products", opener=Opener())
    result = connector.sync("tenant-a", field_map={"designation": "description", "unit": "unit"},
                            kind="supplier_catalogue", connector_key="rest-main")
    assert captured[0][1]["field_map"]["external_ref"] == "id"
    assert result["next_cursor"] == "p2"

    class MissingIdOpener:
        def open(self, _request, timeout):
            class MissingIdResponse(Response):
                def read(self, _limit): return json.dumps({"items": [{"description": "PPR pipe"}], "next_cursor": None}).encode()
            return MissingIdResponse()

    with pytest.raises(ValueError, match="record ID field is missing"):
        RestReadOnlyConnector("https://api.example.test/products", opener=MissingIdOpener()).sync(
            "tenant-a", field_map={"designation": "description"}, kind="supplier_catalogue",
        )


def test_rest_connector_retries_transient_read_with_bounded_backoff(monkeypatch):
    import json
    from urllib.error import HTTPError
    from app.connectors.rest_readonly import RestReadOnlyConnector

    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "api.example.test")
    sleeps = []
    monkeypatch.setattr("app.connectors.common.time.sleep", sleeps.append)

    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *_args): pass
        def read(self, _limit): return json.dumps([]).encode()

    class Opener:
        calls = 0
        def open(self, _request, timeout):
            assert timeout == 10
            self.calls += 1
            if self.calls == 1:
                raise HTTPError("https://api.example.test/products", 503, "retry", {}, None)
            return Response()

    opener = Opener()
    rows, cursor = RestReadOnlyConnector("https://api.example.test/products", opener=opener).fetch()
    assert rows == [] and cursor is None
    assert opener.calls == 2 and sleeps == [0.25]


def test_sql_connector_enforces_verified_tls_allowlist_and_read_only_transaction(monkeypatch):
    from app.connectors.sql_readonly import SqlReadOnlyConnector

    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "sql.example.test:5432")
    dsn = "host=sql.example.test port=5432 dbname=customer sslmode=verify-full user=reader password=local-test"

    class Cursor:
        def fetchall(self):
            return [{"description": "Tube PPR DN25", "updated_at": "2026-12-10", "id": 1}]

    class Conn:
        calls = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def execute(self, statement, params=None):
            self.calls.append((statement, params))
            return Cursor()

    conn = Conn()

    def fake_connect(_dsn, **kwargs):
        assert kwargs["connect_timeout"] == 10
        return conn

    connector = SqlReadOnlyConnector(dsn, "public.knowledge_view", field_map={"designation": "description"}, updated_at_column="updated_at", primary_key_column="id", connection_factory=fake_connect)
    rows, cursor = connector.fetch(limit=2)
    assert rows[0]["description"] == "Tube PPR DN25"
    assert cursor == '{"updated_at": "2026-12-10", "id": 1}'
    assert conn.calls[0][0] == "SET TRANSACTION READ ONLY"
    assert conn.calls[1][0] == "SET LOCAL statement_timeout = '10000ms'"
    with pytest.raises(ValueError, match="verify-full"):
        SqlReadOnlyConnector(dsn.replace("verify-full", "disable"), "public.knowledge_view", field_map={"designation": "description"}, updated_at_column="updated_at", primary_key_column="id")


def test_sql_connector_retries_transient_connection_failure(monkeypatch):
    import psycopg
    from app.connectors.sql_readonly import SqlReadOnlyConnector

    monkeypatch.setenv("CUSTOMER_CONNECTOR_ALLOWLIST", "sql.example.test:5432")
    monkeypatch.setattr("app.connectors.common.time.sleep", lambda _seconds: None)
    dsn = "host=sql.example.test port=5432 dbname=customer sslmode=verify-full user=reader password=local-test"
    class Cursor:
        def fetchall(self): return []
    class Conn:
        def __enter__(self): return self
        def __exit__(self, *_args): pass
        def execute(self, *_args): return Cursor()

    attempts = []
    def connect(_dsn, **_kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise psycopg.OperationalError("temporary connection reset")
        return Conn()

    connector = SqlReadOnlyConnector(dsn, "public.knowledge_view", field_map={"designation": "description"},
                                     updated_at_column="updated_at", primary_key_column="id", connection_factory=connect)
    rows, _cursor = connector.fetch()
    assert rows == [] and len(attempts) == 2


def test_estimate_export_treats_source_text_as_literal():
    from app.api.customer_knowledge import _export_xlsx

    response = _export_xlsx({"lines": [{
        "line": 1, "designation": "=HYPERLINK(\"https://example.test\")", "quantity": 1,
        "unit": "u", "scope": "product", "status": "unresolved",
        "unit_price_ht": None, "total_ht": None, "price_source": None,
        "price_source_row": None, "source_reference": None,
    }]})
    import asyncio

    async def collect():
        return b"".join([chunk async for chunk in response.body_iterator])

    content = asyncio.run(collect())
    workbook = __import__("openpyxl").load_workbook(io.BytesIO(content), read_only=True)
    assert workbook.active["B2"].data_type == "s"
    assert workbook.active["B2"].value.startswith("'=HYPERLINK")
    workbook.close()


def test_pdf_narrative_document_can_be_kept_as_tenant_requirement_only(monkeypatch):
    from app.customer_knowledge import import_tender_boq, new_tenant, get_connection

    tenant_id, _key = new_tenant("PDF requirement fixture")
    monkeypatch.setattr("app.pipeline.orchestrator.run_pipeline", lambda *_args, **_kwargs: {
        "classification": {"kind": "clean_pdf"},
        "extracted": {"confidence": 0.91, "devis": {"file": "fixture_cctp.pdf", "narrative_text": "Le réseau doit respecter la norme NF C 15-100."}, "lignes": []},
    })
    monkeypatch.setattr("app.pipeline.orchestrator.extract_cps_requirements_from_result", lambda _result: [{
        "designation": "Respecter la norme NF C 15-100", "quantity": None, "unit": None,
        "confidence": 0.91, "metadata": {"source_file": "fixture_cctp.pdf", "source_page": 2, "source": "narrative_text"},
    }])
    try:
        result = import_tender_boq(tenant_id, "fixture_cctp.pdf", b"%PDF-1.4 synthetic fixture")
        assert result["document_type"] == "CCTP"
        assert result["line_count"] == 0 and result["requirement_count"] == 1
        stored = __import__("app.customer_knowledge", fromlist=["get_tender_boq"]).get_tender_boq(tenant_id, result["tender_id"])
        assert stored["analysis"]["requirements"][0]["metadata"]["source_page"] == 2
    finally:
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id=?", (tenant_id,))


def test_tenant_dossier_groups_documents_and_surfaces_cross_document_conflicts(monkeypatch):
    from fastapi import FastAPI
    from app.api.customer_knowledge import router
    from app.customer_knowledge import new_tenant, get_connection

    tenant_id, key = new_tenant("Dossier integration fixture")
    other_tenant, other_key = new_tenant("Other dossier fixture")
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/customer-knowledge")
    client = TestClient(app)
    monkeypatch.setattr("app.pipeline.orchestrator.run_pipeline", lambda *_args, **_kwargs: {
        "classification": {"kind": "clean_pdf"},
        "extracted": {"confidence": 0.91, "extractor": "native", "devis": {"file": "CCTP.pdf", "narrative_text": "Câble U1000 R2V 3G2.5 conforme NF C 15-100."}, "lignes": []},
    })
    monkeypatch.setattr("app.pipeline.orchestrator.extract_cps_requirements_from_result", lambda _result: [{
        "designation": "Câble U1000 R2V 3G2.5 conforme NF C 15-100", "quantity": None, "unit": None,
        "confidence": 0.91, "metadata": {"source": "narrative_text", "source_file": "CCTP.pdf", "source_page": 1,
        "evidence_text": "Câble U1000 R2V 3G2.5 conforme NF C 15-100", "technical_attributes": {"standards": ["NF C 15-100"]}},
    }])
    headers = {"X-Customer-Key": key}
    try:
        dossier = client.post("/api/v1/customer-knowledge/dossiers", headers=headers, json={"name": "AO fixture"})
        assert dossier.status_code == 200
        dossier_id = dossier.json()["dossier_id"]
        for filename, quantity in (("DPGF.csv", 3), ("BPU.csv", 4)):
            content = f"Désignation;Unité;Quantité\nCâble U1000 R2V 3G2.5;m;{quantity}\n".encode()
            response = client.post(f"/api/v1/customer-knowledge/dossiers/{dossier_id}/documents", headers=headers,
                                   files={"file": (filename, content, "text/csv")})
            assert response.status_code == 200, response.text
        pdf = client.post(f"/api/v1/customer-knowledge/dossiers/{dossier_id}/documents", headers=headers,
                          files={"file": ("CCTP.pdf", b"%PDF-1.4 fixture", "application/pdf")})
        assert pdf.status_code == 200, pdf.text
        other_read = client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}", headers={"X-Customer-Key": other_key})
        assert other_read.status_code == 404
        workspace = client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}", headers=headers)
        assert workspace.status_code == 200
        body = workspace.json()
        assert len(body["documents"]) == 3 and len(body["requirements"]) == 1
        assert {doc["document_type"] for doc in body["documents"]} == {"CCTP", "DPGF", "BPU"}
        assert body["requirements"][0]["metadata"]["source_page"] == 1
        pdf_id = next(doc["document_id"] for doc in body["documents"] if doc["document_type"] == "CCTP")
        source = client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}/documents/{pdf_id}/source", headers=headers)
        assert source.status_code == 200 and source.content == b"%PDF-1.4 fixture"
        assert client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}/documents/{pdf_id}/source", headers={"X-Customer-Key": other_key}).status_code == 404
        assert body["relationships"]["duplicate_candidates"]
        assert body["relationships"]["quantity_unit_conflicts"][0]["conflict_fields"] == ["quantity"]
        assert body["relationships"]["requirement_to_boq_candidates"]
        dpgf_line = next(line for line in body["lines"] if line["source_name"] == "DPGF.csv")
        corrected = client.post(
            f"/api/v1/customer-knowledge/dossiers/{dossier_id}/lines/{dpgf_line['line_key']}/corrections",
            headers=headers, json={"quantity": 5, "reason": "Corrected against the issued quantity schedule."},
        )
        assert corrected.status_code == 200 and corrected.json()["revision"] == 1
        corrected_dossier = client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}", headers=headers).json()
        corrected_line = next(line for line in corrected_dossier["lines"] if line["line_key"] == dpgf_line["line_key"])
        assert corrected_line["quantity"] == "5" and corrected_line["correction_status"] == "pending"
        reviewer = client.post("/api/v1/customer-knowledge/members", headers=headers,
                               json={"email":"dossier-reviewer@example.test","display_name":"Reviewer","role":"reviewer","key_name":"review"})
        assert reviewer.status_code == 200
        reviewer_headers = {"X-Customer-Key": reviewer.json()["api_key"]}
        approved = client.post(
            f"/api/v1/customer-knowledge/dossiers/{dossier_id}/lines/{dpgf_line['line_key']}/corrections/review",
            headers=reviewer_headers, json={"action":"approve","reason":"Verified in the source scan."},
        )
        assert approved.status_code == 200 and approved.json()["status"] == "approved"
        next_revision = client.post(
            f"/api/v1/customer-knowledge/dossiers/{dossier_id}/lines/{dpgf_line['line_key']}/corrections",
            headers=headers, json={"quantity": 6, "reason": "Test rejected revision."},
        )
        assert next_revision.status_code == 200 and next_revision.json()["revision"] == 2
        rejected = client.post(
            f"/api/v1/customer-knowledge/dossiers/{dossier_id}/lines/{dpgf_line['line_key']}/corrections/review",
            headers=reviewer_headers, json={"action":"reject","reason":"Does not match the source."},
        )
        assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
        history = client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}/lines/{dpgf_line['line_key']}/corrections", headers=headers)
        assert history.status_code == 200 and len(history.json()["items"]) == 2
        assert history.json()["items"][0]["changed_by"] != history.json()["items"][0]["reviewed_by"]
        effective = client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}", headers=headers).json()
        effective_line = next(line for line in effective["lines"] if line["line_key"] == dpgf_line["line_key"])
        assert effective_line["quantity"] == "5" and effective_line["correction_status"] == "rejected"
        estimate = client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}/estimate", headers=headers)
        assert estimate.status_code == 200 and estimate.json()["eligible_lines"] == 2
        assert estimate.json()["unresolved_lines"] == 2
        assert next(line for line in estimate.json()["lines"] if line["line_key"] == dpgf_line["line_key"])["quantity"] == 5
        exported = client.get(f"/api/v1/customer-knowledge/dossiers/{dossier_id}/estimate.xlsx", headers=headers)
        assert exported.status_code == 200 and exported.content[:2] == b"PK"
    finally:
        client.close()
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_id, other_tenant))
