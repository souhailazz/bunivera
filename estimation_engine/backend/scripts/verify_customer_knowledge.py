"""Disposable two-tenant integration test; synthetic prices are never retained."""
from __future__ import annotations

import io
import json
import argparse
import time
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from openpyxl import Workbook, load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.api.customer_knowledge import router  # noqa: E402
from app.customer_knowledge import new_tenant  # noqa: E402
from app.db import get_connection  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Use the running local API instead of in-process TestClient")
    args = parser.parse_args()
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/customer-knowledge")
    client = httpx.Client(base_url="http://127.0.0.1:8001", timeout=30) if args.live else TestClient(app)
    tenant_a, key_a = new_tenant("Integration fixture A")
    tenant_b, key_b = new_tenant("Integration fixture B")
    prefix = "/api/v1/customer-knowledge"
    try:
        print("fixture tenants ready", flush=True)
        assert client.get(prefix + "/items").status_code == 401
        headers_a = {"X-Customer-Key": key_a}
        headers_b = {"X-Customer-Key": key_b}
        assert client.get(prefix + "/connection-test", headers=headers_a).json()["tenant_id"] == tenant_a
        assert client.get(prefix + "/connection-test", headers=headers_b).json()["tenant_id"] == tenant_b
        created = client.post(prefix + "/members", headers=headers_a, json={"email":"estimator@example.test","display_name":"Fixture Estimator","role":"estimator","key_name":"integration estimator"})
        assert created.status_code == 200, created.text
        estimator_key = created.json()["api_key"]
        headers_estimator = {"X-Customer-Key":estimator_key}
        assert client.get(prefix + "/me",headers=headers_estimator).json()["role"] == "estimator"
        assert client.get(prefix + "/members",headers=headers_estimator).status_code == 403
        assert client.post(prefix + "/imports/tabular", headers=headers_estimator, data={"kind":"supplier_catalogue"},
                           files={"file":("denied.csv",b"Designation;Unit\nDenied;u\n","text/csv")}).status_code == 403
        catalogue = "Référence;Désignation;Unité;Prix unitaire HT;Devise;Spécifications;Validité\nPPR-25;Tube PPR DN25;m;12.50;MAD;{\"material\":\"PPR\"};2027-12-31\n".encode()
        import_data = {"kind": "supplier_catalogue", "supplier_name": "Synthetic supplier"}
        started = time.perf_counter()
        upload = client.post(prefix + "/imports/tabular", headers=headers_a, data=import_data, files={"file": ("synthetic_catalogue.csv", catalogue, "text/csv")})
        import_seconds = round(time.perf_counter() - started, 3)
        assert upload.status_code == 200, upload.text
        assert upload.json()["rows_imported"] == 1
        print("catalogue imported", flush=True)
        duplicate = client.post(prefix + "/imports/tabular", headers=headers_a, data=import_data, files={"file": ("synthetic_catalogue.csv", catalogue, "text/csv")})
        assert duplicate.json()["status"] == "duplicate"
        item = client.get(prefix + "/items", headers=headers_a).json()["items"][0]
        assert item["price_ht"] == 12.5 and item["approval_status"] == "pending"
        assert client.get(prefix + "/items", headers=headers_b).json()["items"] == []
        company_b_csv = "Référence;Désignation;Unité;Prix unitaire HT;Devise;Validité\nB-PPR25;Tube PPR DN25;m;20.00;MAD;2027-12-31\n".encode()
        company_b_import = client.post(prefix + "/imports/tabular", headers=headers_b, data=import_data,
                                       files={"file": ("company_b_catalogue.csv", company_b_csv, "text/csv")})
        assert company_b_import.status_code == 200 and company_b_import.json()["rows_imported"] == 1
        company_b_item = client.get(prefix + "/items", headers=headers_b).json()["items"][0]
        assert client.post(prefix + f"/items/{company_b_item['item_id']}/approve", headers=headers_b,
                           json={"reason": "Synthetic company B source verification"}).status_code == 200
        request = {"currency": "MAD", "lines": [{"designation": "Tube PPR DN25", "quantity": 3, "unit": "m", "scope": "product"}]}
        before = client.post(prefix + "/estimate/preview", headers=headers_a, json=request).json()
        assert before["auto_priced_lines"] == 0 and before["unresolved_lines"] == 1
        cross_approval = client.post(prefix + f"/items/{item['item_id']}/approve", headers=headers_b, json={"reviewer_id": "test", "reason": "test only"})
        assert cross_approval.status_code == 404
        forbidden_approval = client.post(prefix + f"/items/{item['item_id']}/approve", headers=headers_estimator, json={"reason":"insufficient role"})
        assert forbidden_approval.status_code == 403
        reviewer=client.post(prefix + "/members",headers=headers_a,json={"email":"reviewer@example.test","display_name":"Fixture Reviewer","role":"reviewer","key_name":"integration reviewer"})
        assert reviewer.status_code == 200
        headers_reviewer={"X-Customer-Key":reviewer.json()["api_key"]}
        approved = client.post(prefix + f"/items/{item['item_id']}/approve", headers=headers_reviewer, json={"reason": "Synthetic integration only"})
        assert approved.status_code == 200, approved.text
        audit_item=client.get(prefix+"/items",headers=headers_a).json()["items"][0]
        assert audit_item["approved_by"] == client.get(prefix+"/me",headers=headers_reviewer).json()["user_id"]
        print("catalogue approved", flush=True)
        viewer=client.post(prefix+"/members",headers=headers_a,json={"email":"viewer@example.test","display_name":"Fixture Viewer","role":"viewer","key_name":"integration viewer"})
        assert viewer.status_code == 200
        headers_viewer={"X-Customer-Key":viewer.json()["api_key"]}
        assert client.post(prefix+"/dossiers",headers=headers_viewer,json={"name":"not allowed"}).status_code == 403
        # Exercise indexed retrieval beyond the former 1,000-row scan cap.
        # Rows are clearly synthetic and are deleted with the fixture tenant.
        scale_rows = ["Référence;Désignation;Unité;Prix unitaire HT;Devise;Validité"]
        for index in range(1004):
            if index == 1003:
                ref, designation = "SCALE-TARGET-1004", "Unique indexed rotor assembly target"
            else:
                ref, designation = f"SCALE-{index:04d}", f"Synthetic catalogue item {index:04d}"
            scale_rows.append(f"{ref};{designation};u;1.00;MAD;2027-12-31")
        scale_csv = ("\n".join(scale_rows) + "\n").encode()
        scale_import = client.post(
            prefix + "/imports/tabular", headers=headers_a,
            data={"kind": "supplier_catalogue", "supplier_name": "Synthetic scale fixture"},
            files={"file": ("synthetic_scale.csv", scale_csv, "text/csv")},
        )
        assert scale_import.status_code == 200 and scale_import.json()["rows_imported"] == 1004, scale_import.text
        scale_match = client.post(prefix + "/match", headers=headers_a, json={"designation": "Unique indexed rotor assembly target", "unit": "u", "scope": "product"})
        assert scale_match.status_code == 200 and scale_match.json()["items"], scale_match.text
        assert scale_match.json()["items"][0]["reference"] == "SCALE-TARGET-1004", scale_match.json()
        after = client.post(prefix + "/estimate/preview", headers=headers_a, json=request).json()
        assert after["auto_priced_lines"] == 1 and after["subtotal_priced_ht"] == 37.5, after
        company_b_estimate = client.post(prefix + "/estimate/preview", headers=headers_b, json=request).json()
        assert company_b_estimate["auto_priced_lines"] == 1 and company_b_estimate["subtotal_priced_ht"] == 60
        export = client.post(prefix + "/estimate/preview.xlsx", headers=headers_a, json=request)
        assert export.status_code == 200 and export.content[:2] == b"PK"
        wb = load_workbook(io.BytesIO(export.content), read_only=True)
        assert wb.active["H2"].value == 37.5
        wb.close()
        boq = "Désignation;Unité;Quantité\nTube PPR DN25;m;3\nTube PPR DN40;m;\n".encode()
        stage = time.perf_counter()
        tender_upload = client.post(prefix + "/tenders/boq", headers=headers_a, files={"file": ("synthetic_boq.csv", boq, "text/csv")})
        csv_extraction_seconds = round(time.perf_counter() - stage, 3)
        assert tender_upload.status_code == 200, tender_upload.text
        tender_id = tender_upload.json()["tender_id"]
        assert tender_upload.json()["line_count"] == 2
        print("csv tender imported", flush=True)
        assert client.get(prefix + f"/tenders/{tender_id}", headers=headers_b).status_code == 404
        assert client.get(prefix + f"/tenders/{tender_id}/source", headers=headers_b).status_code == 404
        stage = time.perf_counter()
        tender_estimate = client.get(prefix + f"/tenders/{tender_id}/estimate", headers=headers_a)
        csv_estimate_seconds = round(time.perf_counter() - stage, 3)
        assert tender_estimate.status_code == 200, tender_estimate.text
        assert tender_estimate.json()["auto_priced_lines"] == 1
        assert tender_estimate.json()["unresolved_lines"] == 1
        assert tender_estimate.json()["subtotal_priced_ht"] == 37.5
        company_b_tender = client.post(prefix + "/tenders/boq", headers=headers_b,
                                       files={"file": ("same_synthetic_boq.csv", boq, "text/csv")})
        assert company_b_tender.status_code == 200
        company_b_tender_estimate = client.get(prefix + f"/tenders/{company_b_tender.json()['tender_id']}/estimate", headers=headers_b)
        assert company_b_tender_estimate.status_code == 200
        assert company_b_tender_estimate.json()["subtotal_priced_ht"] == 60
        tender_export = client.get(prefix + f"/tenders/{tender_id}/estimate.xlsx", headers=headers_a)
        assert tender_export.status_code == 200 and tender_export.content[:2] == b"PK"
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Référence", "Désignation", "Unité", "Quantité", "Prix unitaire HT"])
        sheet.append(["PPR-25", "Tube PPR DN25", "m", 3, None])
        stream = io.BytesIO()
        workbook.save(stream)
        stage = time.perf_counter()
        excel_upload = client.post(prefix + "/tenders/boq", headers=headers_a, files={"file": ("synthetic_boq.xlsx", stream.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
        xlsx_extraction_seconds = round(time.perf_counter() - stage, 3)
        assert excel_upload.status_code == 200, excel_upload.text
        assert excel_upload.json()["line_count"] == 1, excel_upload.text
        print("xlsx tender imported", flush=True)
        excel_estimate = client.get(prefix + f"/tenders/{excel_upload.json()['tender_id']}/estimate", headers=headers_a)
        assert excel_estimate.status_code == 200 and excel_estimate.json()["auto_priced_lines"] == 1, excel_estimate.text
        runs = client.get(prefix + "/sync-runs", headers=headers_a).json()["items"]
        assert len(runs) == 3 and sum(run["status"] == "duplicate" for run in runs) == 1
        assert sum(run["status"] == "completed" for run in runs) == 2
        company_b_runs = client.get(prefix + "/sync-runs", headers=headers_b).json()["items"]
        assert len(company_b_runs) == 1 and company_b_runs[0]["rows_imported"] == 1
        discount_catalogue = "Référence;Désignation;Unité;Prix unitaire HT;Remise %;Devise;Validité\nV20;Vanne DN20;u;100;12.5;MAD;2027-12-31\n".encode()
        discount_upload = client.post(prefix + "/imports/tabular", headers=headers_a, data=import_data, files={"file": ("synthetic_discount.csv", discount_catalogue, "text/csv")})
        assert discount_upload.status_code == 200 and discount_upload.json()["rows_imported"] == 1
        discount_item = next(item for item in client.get(prefix + "/items", headers=headers_a).json()["items"] if item["external_ref"] == "V20")
        assert discount_item["list_price_ht"] == 100 and discount_item["discount_pct"] == 12.5 and discount_item["price_ht"] == 87.5
        assert client.post(prefix + f"/items/{discount_item['item_id']}/approve", headers=headers_a, json={"reviewer_id": "fixture", "reason": "Synthetic discount only"}).status_code == 200
        discounted = client.post(prefix + "/estimate/preview", headers=headers_a, json={"currency": "MAD", "lines": [{"designation": "Vanne DN20", "quantity": 2, "unit": "u", "scope": "product"}]}).json()
        assert discounted["subtotal_priced_ht"] == 175
        dossier_created = client.post(prefix + "/dossiers", headers=headers_a, json={"name": "Synthetic grouped tender"})
        assert dossier_created.status_code == 200
        dossier_id = dossier_created.json()["dossier_id"]
        for filename, quantity in (("DPGF.csv", 3), ("BPU.csv", 4)):
            source = f"Désignation;Unité;Quantité\nTube PPR DN25;m;{quantity}\n".encode()
            response = client.post(prefix + f"/dossiers/{dossier_id}/documents", headers=headers_a,
                                   files={"file": (filename, source, "text/csv")})
            assert response.status_code == 200 and response.json()["status"] == "parsed", response.text
        grouped = client.get(prefix + f"/dossiers/{dossier_id}", headers=headers_a)
        assert grouped.status_code == 200 and len(grouped.json()["documents"]) == 2
        assert grouped.json()["relationships"]["quantity_unit_conflicts"]
        line_to_correct = grouped.json()["lines"][0]
        correction = client.post(prefix+f"/dossiers/{dossier_id}/lines/{line_to_correct['line_key']}/corrections",
                                 headers=headers_estimator,json={"quantity":5,"reason":"Synthetic review correction."})
        assert correction.status_code == 200 and correction.json()["status"] == "pending"
        correction_review = client.post(prefix+f"/dossiers/{dossier_id}/lines/{line_to_correct['line_key']}/corrections/review",
                                        headers=headers_reviewer,json={"action":"approve","reason":"Verified in synthetic source."})
        assert correction_review.status_code == 200 and correction_review.json()["status"] == "approved"
        correction_history = client.get(prefix+f"/dossiers/{dossier_id}/lines/{line_to_correct['line_key']}/corrections",headers=headers_a)
        assert correction_history.status_code == 200 and len(correction_history.json()["items"]) == 1
        grouped_doc_id = grouped.json()["documents"][0]["document_id"]
        assert client.get(prefix+f"/dossiers/{dossier_id}/documents/{grouped_doc_id}/source",headers=headers_a).status_code == 200
        assert client.get(prefix+f"/dossiers/{dossier_id}/documents/{grouped_doc_id}/source",headers=headers_b).status_code == 404
        assert client.get(prefix + f"/dossiers/{dossier_id}", headers=headers_b).status_code == 404
        grouped_estimate = client.get(prefix + f"/dossiers/{dossier_id}/estimate", headers=headers_a)
        assert grouped_estimate.status_code == 200 and grouped_estimate.json()["eligible_lines"] == 2
        assert any(line["correction_status"] == "approved" and line["quantity"] == 5 for line in grouped_estimate.json()["lines"])
        expected_corrected_total = 87.5 + (5 - float(line_to_correct["quantity"])) * 12.5
        assert grouped_estimate.json()["auto_priced_lines"] == 2
        assert grouped_estimate.json()["subtotal_priced_ht"] == expected_corrected_total
        grouped_export = client.get(prefix + f"/dossiers/{dossier_id}/estimate.xlsx", headers=headers_a)
        assert grouped_export.status_code == 200 and grouped_export.content[:2] == b"PK"
        print(json.dumps({"status": "PASS", "mode": "live_http" if args.live else "in_process", "tenants": 2, "memberships_and_roles": True, "reviewer_identity_bound_to_key": True, "role_denied_admin_and_approval": True, "synthetic_catalogue_rows": 3, "indexed_catalogue_rows": 1004, "indexed_match_target_found": True, "synthetic_csv_tender_rows": 2, "synthetic_xlsx_tender_rows": 1, "duplicate_skipped": True, "cross_tenant_read_denied": True, "cross_tenant_approval_denied": True, "pending_unpriced": True, "company_a_total": 37.5, "company_b_total_same_tender": 60, "negotiated_discount_total": 175, "unresolved_row_visible": True, "dossier_documents_grouped": len(grouped.json()["documents"]), "cross_document_conflicts_reported": bool(grouped.json()["relationships"]["quantity_unit_conflicts"]), "correction_revision_persisted_and_approved": True, "correction_reflected_in_estimate": True, "dossier_estimate_export_verified": True, "xlsx_verified": True, "timings_seconds": {"catalogue_import": import_seconds, "csv_extraction": csv_extraction_seconds, "csv_estimate": csv_estimate_seconds, "xlsx_extraction": xlsx_extraction_seconds}}))
    finally:
        client.close()
        with get_connection() as conn:
            conn.execute("DELETE FROM customer_tenants WHERE tenant_id IN (?,?)", (tenant_a, tenant_b))


if __name__ == "__main__":
    main()
