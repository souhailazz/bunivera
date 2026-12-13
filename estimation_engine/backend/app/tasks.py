"""ARQ background tasks for the unified database import pipeline.

Two task functions:
  - import_fournisseur(ctx, import_id)  — ingest a supplier catalogue
  - import_devise(ctx, import_id)       — ingest a historical quote

Both follow the same pattern:
  1. Load import record from DB
  2. Skip if the uploaded bytes already have a completed canonical import
  3. Mark as running
  4. Run the appropriate extractor (Excel heuristic → Gemini fallback)
  5. Persist results via repo_unified
  6. Mark as succeeded or failed
"""
from __future__ import annotations

import json
import re
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import repo_unified, storage
from .config import settings
from .extractors.normalizer import normalize_text
from .pipeline.estimation import EstimateConfig
from .pipeline.orchestrator import persist_cps_requirements_for_result, run_pipeline


def _ensure_legacy_tasks_enabled() -> None:
    if settings.customer_mode:
        raise RuntimeError("Legacy global-data worker tasks are disabled in customer mode.")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_payload(import_record: dict[str, Any]) -> dict[str, Any]:
    raw = import_record.get("payload_json") or "{}"
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return {}


def _classify_import_outcome(
    *,
    document_id: Any,
    visible_api_rows: int,
    partial_reasons: list[str],
) -> tuple[str, list[str]]:
    """Keep job status aligned with what was actually persisted.

    A source document can be useful without containing product/quote rows:
    RC, CPS and CCTP files commonly contribute requirements and evidence only.
    Such an import is partial, not skipped. Only an import that failed to
    create a canonical document is classified as skipped for having no rows.
    """
    reasons = list(partial_reasons)
    if visible_api_rows <= 0:
        if document_id is None:
            return "skipped", reasons
        reasons.append("No extractable quote rows; source document persisted.")
        return "partial", reasons
    if reasons:
        return "partial", reasons
    return "success", reasons


def _get_file_path(import_record: dict[str, Any]) -> Path:
    rel = import_record.get("relative_path")
    if not rel:
        raise ValueError("Chemin de fichier manquant dans l'import.")
    return storage.from_relative_path(str(rel))


def _skip_if_already_processed(import_id: str, file_path: Path) -> dict[str, Any] | None:
    duplicate = repo_unified.get_processed_file_for_path(file_path)
    if duplicate is None:
        return None

    rows = int(duplicate.get("line_items") or 0)
    repo_unified.set_import_skipped(import_id, rows_imported=rows)
    return {
        "job_id": import_id,
        "status": "skipped",
        "reason": "duplicate_file",
        "file_id": duplicate.get("file_id"),
        "document_id": duplicate.get("document_id"),
        "document_type": duplicate.get("document_type"),
        "rows_imported": rows,
    }


def _clean_import_title(value: Any, fallback: str) -> str:
    text = str(value or "").strip() or fallback
    text = re.sub(r"^[a-f0-9]{32}[\s_-]+", "", text, flags=re.IGNORECASE)
    return text or fallback


def _parser_name_for_path(file_path: Path, *, import_type: str, api_key: str | None) -> str:
    suffix = file_path.suffix.lower()
    if suffix in {".xls", ".xlsx", ".xlsm", ".csv"}:
        return "xlsx_reader" if suffix != ".csv" else "csv_reader"
    if suffix == ".pdf" and api_key:
        return f"{import_type}_pdf_llm"
    if suffix == ".pdf":
        return "pdf_text"
    return f"{import_type}_parser"


def _parse_confidence(rows_imported: int) -> float:
    if rows_imported >= 5:
        return 92.0
    if rows_imported > 0:
        return 74.0
    return 35.0


def _log_import_diagnostic(**fields: Any) -> None:
    payload = " ".join(f"{key}={value}" for key, value in fields.items())
    print(f"IMPORT_DIAGNOSTIC {payload}", flush=True)


async def process_pipeline_job(_ctx: dict[str, Any], import_id: str) -> dict[str, Any]:
    """Run the full Bunivera async dossier pipeline for one uploaded file."""
    _ensure_legacy_tasks_enabled()
    record = repo_unified.get_import(import_id)
    if record is None:
        raise RuntimeError(f"Job introuvable: {import_id}")

    try:
        file_path = _get_file_path(record)
        skipped = _skip_if_already_processed(import_id, file_path)
        if skipped:
            return skipped

        repo_unified.set_import_running(import_id)
        payload = _parse_payload(record)
        api_key: str | None = payload.get("api_key") or settings.gemini_api_key
        model: str = payload.get("model") or settings.gemini_model
        result = run_pipeline(file_path, api_key=api_key, model=model, persist=True)
        rows = len(((result.get("extracted") or {}).get("lignes") or []))
        persisted = result.get("persisted") or {}
        document_id = persisted.get("document_id")
        visible_api_rows = (
            repo_unified.count_visible_line_items_for_document(int(document_id))
            if document_id
            else persisted.get("line_items")
        )
        _log_import_diagnostic(
            import_id=import_id,
            import_type=str(record.get("import_type") or "pipeline"),
            filename=file_path.name,
            file_type=file_path.suffix.lstrip("."),
            raw_candidates=rows,
            saved_line_items=persisted.get("line_items"),
            staged_lignes=(
                repo_unified.count_staged_lines_for_file(int(persisted["file_id"]))
                if persisted.get("file_id")
                else None
            ),
            visible_api_rows=visible_api_rows,
        )
        quality_reasons = []
        validation_errors = persisted.get("validation_errors") or []
        if validation_errors:
            quality_reasons.extend(str(item) for item in validation_errors[:8])
        if document_id:
            spec_warnings = repo_unified.count_extracted_specs_for_document(
                int(document_id),
                statuses=["rejected", "needs_review"],
            )
            if spec_warnings:
                quality_reasons.append(f"{spec_warnings} rejected/needs-review specs")
        if not visible_api_rows:
            repo_unified.set_import_skipped(import_id, rows_imported=0, reason="No useful rows inserted.")
        elif quality_reasons:
            repo_unified.set_import_partial(import_id, int(visible_api_rows or rows or 0), quality_reasons)
        else:
            repo_unified.set_import_success(import_id, int(visible_api_rows or rows or 0))
        return {
            "job_id": import_id,
            "rows_imported": rows,
            "classification": result.get("classification"),
            "persisted": result.get("persisted"),
        }
    except Exception as exc:
        error_text = f"{exc}\n\n{traceback.format_exc()}"
        repo_unified.set_import_failed(import_id, error_text)
        raise


# ---------------------------------------------------------------------------
# Import: fournisseur
# ---------------------------------------------------------------------------


async def import_fournisseur(_ctx: dict[str, Any], import_id: str) -> dict[str, Any]:
    """Ingest a fournisseur catalogue file (Excel/CSV/PDF)."""
    _ensure_legacy_tasks_enabled()
    record = repo_unified.get_import(import_id)
    if record is None:
        raise RuntimeError(f"Import introuvable: {import_id}")

    file_id: int | None = None
    run_id: int | None = None

    try:
        file_path = _get_file_path(record)
        skipped = _skip_if_already_processed(import_id, file_path)
        if skipped:
            return skipped

        repo_unified.set_import_running(import_id)
        source_name = str(record.get("file_name") or file_path.name)
        payload = _parse_payload(record)
        api_key: str | None = payload.get("api_key") or settings.gemini_api_key
        model: str = payload.get("model") or settings.gemini_model
        fournisseur_id: str | None = payload.get("fournisseur_id")

        suffix = file_path.suffix.lower()
        extracted: dict[str, Any]
        file_id = repo_unified.upsert_file_record(
            file_path,
            original_filename=source_name,
            source_name=source_name,
            ingestion_status="running",
        )
        run_id = repo_unified.start_ingestion_run(
            file_id,
            parser_name=_parser_name_for_path(file_path, import_type="fournisseur", api_key=api_key),
        )

        if suffix in {".xls", ".xlsx", ".xlsm", ".csv"}:
            from .extractors.fournisseur_excel import extract_fournisseur_excel
            extracted = extract_fournisseur_excel(file_path)
        elif suffix == ".pdf":
            if not api_key and not settings.groq_api_key and settings.llm_provider != "ollama":
                raise ValueError(
                    "Une clé API Gemini/Groq ou LLM_PROVIDER=ollama est requis pour extraire depuis un PDF fournisseur."
                )
            from .extractors.fournisseur_pdf import extract_fournisseur_pdf
            extracted = extract_fournisseur_pdf(
                file_path, 
                api_key=api_key or "",
                model=model,
                groq_api_key=settings.groq_api_key,
                groq_model=settings.groq_model,
            )
        else:
            raise ValueError(f"Format non supporté pour un catalogue fournisseur: {suffix}")

        raw_f = extracted.get("fournisseur") or {}
        produits = extracted.get("produits") or []
        requested_supplier_name = str(payload.get("supplier_name") or "").strip()
        source_url = str(payload.get("source_url") or "").strip()
        if requested_supplier_name:
            raw_f["nom"] = requested_supplier_name
        if source_url and not raw_f.get("site_web"):
            raw_f["site_web"] = source_url
        if source_url:
            accessed_at = datetime.now(timezone.utc).isoformat()
            for product in produits:
                product_details = product.get("details")
                if isinstance(product_details, dict):
                    provenance = dict(product_details)
                elif product_details:
                    provenance = {"parser_details": str(product_details)}
                else:
                    provenance = {}
                provenance.update({
                    "source_url": source_url,
                    "source_accessed_at": accessed_at,
                })
                if product.get("price_type"):
                    provenance["price_type"] = str(product["price_type"])
                product["details"] = provenance
        _log_import_diagnostic(
            import_id=import_id,
            import_type="fournisseur",
            file_id=file_id,
            filename=source_name,
            file_type=suffix.lstrip("."),
            raw_candidates=len(produits),
        )

        # Create or update fournisseur record
        if fournisseur_id:
            # Append to existing fournisseur
            existing = repo_unified.get_fournisseur(fournisseur_id)
            if existing is None:
                fournisseur_id = None

        if not fournisseur_id:
            # Try to find by name to avoid duplicates
            nom = str(raw_f.get("nom") or "").strip() or file_path.stem
            existing_list = repo_unified.list_fournisseurs(q=nom, limit=3)
            match = next(
                (
                    f for f in existing_list
                    if normalize_text(f["nom"]) == normalize_text(nom)
                ),
                None,
            )
            if match:
                fournisseur_id = str(match["id"])
            else:
                new_f = repo_unified.create_fournisseur(
                    nom=nom,
                    ref_fournisseur=raw_f.get("ref_fournisseur"),
                    siret=raw_f.get("siret"),
                    adresse=raw_f.get("adresse"),
                    ville=raw_f.get("ville"),
                    code_postal=raw_f.get("code_postal"),
                    telephone=raw_f.get("telephone"),
                    email=raw_f.get("email"),
                    site_web=raw_f.get("site_web"),
                    domaines=raw_f.get("domaines") or [],
                    commerciaux=raw_f.get("commerciaux") or [],
                    source_file=source_name,
                )
                fournisseur_id = str(new_f["id"])

        # Persist products
        rows_imported = repo_unified.bulk_create_fournisseur_produits(
            fournisseur_id,
            produits,
            source_file=source_name,
        )
        fournisseur_document = repo_unified.persist_document_from_fournisseur(
            file_id=file_id,
            fournisseur=raw_f,
            produits=produits,
            source_file=source_name,
        )
        visible_count = repo_unified.count_visible_line_items_for_document(
            int(fournisseur_document["document_id"])
        )
        _log_import_diagnostic(
            import_id=import_id,
            import_type="fournisseur",
            file_id=file_id,
            filename=source_name,
            file_type=suffix.lstrip("."),
            raw_candidates=len(produits),
            persisted_products=rows_imported,
            saved_line_items=fournisseur_document.get("line_items"),
            staged_lignes=repo_unified.count_staged_lines_for_file(file_id),
            visible_api_rows=visible_count,
        )

        repo_unified.finish_ingestion_run(
            run_id,
            status="success",
            rows_extracted=rows_imported,
        )
        repo_unified.update_file_ingestion(
            file_id,
            ingestion_status="ocr_needed" if extracted.get("needs_ocr") else "parsed",
            ocr_used=bool(extracted.get("ocr_used")),
            ocr_confidence=extracted.get("ocr_confidence"),
            parse_confidence=20.0 if extracted.get("needs_ocr") else _parse_confidence(rows_imported),
        )
        if rows_imported <= 0:
            repo_unified.set_import_skipped(import_id, rows_imported=0, reason="No useful supplier product rows inserted.")
        else:
            repo_unified.set_import_success(import_id, rows_imported)
        return {
            "fournisseur_id": fournisseur_id,
            "produits_importes": rows_imported,
        }

    except Exception as exc:
        if run_id is not None:
            repo_unified.finish_ingestion_run(
                run_id,
                status="failed",
                rows_extracted=0,
                errors=[str(exc)],
            )
        if file_id is not None:
            repo_unified.update_file_ingestion(file_id, ingestion_status="failed")
        error_text = f"{exc}\n\n{traceback.format_exc()}"
        repo_unified.set_import_failed(import_id, error_text)
        raise


# ---------------------------------------------------------------------------
# Import: devise
# ---------------------------------------------------------------------------


async def import_devise(_ctx: dict[str, Any], import_id: str) -> dict[str, Any]:
    """Ingest a historical quote file (Excel/PDF)."""
    _ensure_legacy_tasks_enabled()
    record = repo_unified.get_import(import_id)
    if record is None:
        raise RuntimeError(f"Import introuvable: {import_id}")

    file_id: int | None = None
    run_id: int | None = None

    try:
        file_path = _get_file_path(record)
        skipped = _skip_if_already_processed(import_id, file_path)
        if skipped:
            return skipped

        repo_unified.set_import_running(import_id)
        print(f"DEBUG: Storage root: {settings.storage_root}", flush=True)
        print(f"DEBUG: Import record relative path: {record.get('relative_path')}", flush=True)
        print(f"DEBUG: Resolved file_path: {file_path}", flush=True)
        print(f"DEBUG: File exists: {file_path.exists()}", flush=True)
        
        source_name = str(record.get("file_name") or file_path.name)
        payload = _parse_payload(record)
        api_key: str | None = payload.get("api_key") or settings.gemini_api_key
        model: str = payload.get("model") or settings.gemini_model
        requested_project_id = payload.get("project_id")
        if requested_project_id not in (None, ""):
            try:
                requested_project_id = int(requested_project_id)
            except (TypeError, ValueError) as exc:
                raise ValueError("Dossier cible invalide.") from exc
            if repo_unified.get_project_summary(requested_project_id) is None:
                raise ValueError("Dossier cible introuvable.")
        else:
            requested_project_id = None

        suffix = file_path.suffix.lower()
        extracted: dict[str, Any]
        file_id = repo_unified.upsert_file_record(
            file_path,
            original_filename=source_name,
            source_name=source_name,
            ingestion_status="running",
        )
        run_id = repo_unified.start_ingestion_run(
            file_id,
            parser_name=_parser_name_for_path(file_path, import_type="devise", api_key=api_key),
        )

        if suffix in {".xls", ".xlsx", ".xlsm"}:
            repo_unified.update_file_ingestion(file_id, ingestion_status="running", detail_status="Lecture du fichier Excel...")
            from .extractors.devise_excel import extract_devise_excel
            extracted = extract_devise_excel(file_path)
        elif suffix == ".pdf":
            repo_unified.update_file_ingestion(file_id, ingestion_status="running", detail_status="Analyse du PDF (OCR si besoin)...")
            from .extractors.devise_pdf import extract_devise_pdf
            extracted = extract_devise_pdf(
                file_path, 
                api_key=api_key,
                model=model,
                groq_api_key=settings.groq_api_key,
                groq_model=settings.groq_model,
            )
        else:
            raise ValueError(f"Format non supporté pour un devis: {suffix}")

        raw_d = extracted.get("devis") or {}
        lignes = extracted.get("lignes") or []
        display_title = Path(source_name).stem
        raw_candidate_count = len(lignes)
        staged_before = repo_unified.count_staged_lines_for_file(file_id)
        _log_import_diagnostic(
            import_id=import_id,
            import_type="devise",
            file_id=file_id,
            filename=source_name,
            file_type=suffix.lstrip("."),
            raw_candidates=raw_candidate_count,
            extraction_method=raw_d.get("extraction_method"),
        )

        # Try to link lines to known fournisseurs before the validation gate.
        lignes = _match_lignes_to_fournisseurs(lignes)

        # Canonical write path validates and stages bad rows before any legacy rows are committed.
        canonical = repo_unified.persist_document_from_devise(
            file_id=file_id,
            raw_devis=raw_d,
            lignes=lignes,
            source_file=source_name,
            project_id=requested_project_id,
        )
        requirements_summary = {"requirements": 0, "matches": 0}
        try:
            # Keep queued imports aligned with the synchronous pipeline: a
            # canonical document must also persist source-grounded
            # requirements before dossier automation runs.
            requirements_summary = persist_cps_requirements_for_result(
                extracted,
                canonical,
            )
        except Exception as requirement_exc:
            print(
                f"Requirement matching unavailable for document {canonical.get('document_id')}: {requirement_exc}",
                flush=True,
            )
        validation_errors = canonical.get("validation_errors") or []
        doc_id = canonical.get("document_id")
        if doc_id:
            repo_unified.check_price_anomalies(doc_id)
        saved_line_items = int(canonical.get("line_items") or 0)
        staged_after = repo_unified.count_staged_lines_for_file(file_id)
        staged_delta = max(0, staged_after - staged_before)
        visible_api_rows = (
            repo_unified.count_visible_line_items_for_document(int(doc_id))
            if doc_id
            else saved_line_items
        )

        # Create legacy devis record only after canonical validation passes.
        devise = repo_unified.create_devise(
            reference=raw_d.get("reference") or raw_d.get("doc_ref"),
            intitule=_clean_import_title(raw_d.get("intitule") or raw_d.get("projet"), display_title),
            client=raw_d.get("client"),
            date_devis=raw_d.get("date_devis") or raw_d.get("date_document"),
            currency_code=raw_d.get("currency") or raw_d.get("currency_code"),
            source_url=payload.get("source_url"),
            validity_date=raw_d.get("validity_date"),
            tax_basis=raw_d.get("tax_basis"),
            pricing_scope=raw_d.get("pricing_scope") or "historical_quote_ratebook",
            pricing_kind=raw_d.get("pricing_kind") or "historical_estimate",
            montant_ht=raw_d.get("montant_ht") or raw_d.get("doc_total_ht"),
            montant_ttc=raw_d.get("montant_ttc") or raw_d.get("total_ttc"),
            statut=raw_d.get("statut") or "archivé",
            lot=raw_d.get("lot"),
            localisation=raw_d.get("localisation"),
            notes=raw_d.get("notes"),
            source_file=source_name,
        )
        devise_id = str(devise["id"])

        rows_imported = repo_unified.bulk_create_devise_lignes(devise_id, lignes)
        _log_import_diagnostic(
            import_id=import_id,
            import_type="devise",
            file_id=file_id,
            filename=source_name,
            file_type=suffix.lstrip("."),
            raw_candidates=raw_candidate_count,
            validated_lignes=saved_line_items,
            rejected_lignes=staged_delta,
            saved_line_items=saved_line_items,
            staged_lignes=staged_delta,
            visible_api_rows=visible_api_rows,
            legacy_rows=rows_imported,
            loss_stage=(
                "none"
                if raw_candidate_count == visible_api_rows
                else "persistence_or_validation"
                if raw_candidate_count > visible_api_rows
                else "none"
            ),
        )

        # Generate a preliminary estimate as part of the existing import flow.
        # It is intentionally exception-isolated: missing catalogue prices must
        # produce explicit estimate gaps, never fail document ingestion.
        estimate_id = None
        if doc_id:
            try:
                project_id = repo_unified.get_document_project_id(int(doc_id))
                if project_id:
                    automation = repo_unified.run_project_automation(
                        project_id,
                        config=EstimateConfig(
                            target_currency=str(raw_d.get("devise") or "").strip().upper() or None,
                        ),
                    )
                    estimate_id = (automation or {}).get("estimate", {}).get("estimate_id")
            except Exception as estimate_exc:
                # The canonical document remains usable; the import response
                # reports that estimation needs a retry instead of inventing data.
                print(f"Preliminary estimate unavailable for document {doc_id}: {estimate_exc}", flush=True)

        repo_unified.finish_ingestion_run(
            run_id,
            status="success",
            rows_extracted=rows_imported,
        )
        repo_unified.update_file_ingestion(
            file_id,
            ingestion_status="ocr_needed" if extracted.get("needs_ocr") else "parsed",
            ocr_used=bool(extracted.get("ocr_used")),
            ocr_confidence=extracted.get("ocr_confidence"),
            parse_confidence=20.0 if extracted.get("needs_ocr") else _parse_confidence(rows_imported),
            detail_status=(
                "Revue requise: " + "; ".join(str(err) for err in validation_errors[:4])
                if validation_errors
                else None
            ),
            clear_detail_status=not validation_errors,
        )
        partial_reasons = []
        review_only_errors = (
            "MISSING_SUPPLIER",
            "LOW_SUPPLIER_CONFIDENCE",
        )
        blocking_validation_errors = [
            str(err)
            for err in validation_errors
            if not str(err).startswith(review_only_errors)
        ]
        if blocking_validation_errors:
            partial_reasons.extend(blocking_validation_errors[:8])
        if staged_delta:
            partial_reasons.append(f"{staged_delta} rejected/staged line candidates")
        if doc_id:
            spec_warnings = repo_unified.count_extracted_specs_for_document(
                int(doc_id),
                statuses=["rejected", "needs_review"],
            )
            if spec_warnings:
                partial_reasons.append(f"{spec_warnings} rejected/needs-review specs")

        import_outcome, import_outcome_reasons = _classify_import_outcome(
            document_id=doc_id,
            visible_api_rows=visible_api_rows,
            partial_reasons=partial_reasons,
        )
        if import_outcome == "skipped":
            # A truly unpersisted payload is still a skipped import. Once a
            # canonical document exists, zero product rows is partial rather
            # than skipped because requirements/evidence may still be useful.
            repo_unified.set_import_skipped(import_id, rows_imported=0, reason="No useful quote rows inserted.")
        elif import_outcome == "partial":
            repo_unified.set_import_partial(import_id, rows_imported, import_outcome_reasons)
        else:
            repo_unified.set_import_success(import_id, rows_imported)
        return {
            "devise_id": devise_id,
            "document_id": canonical["document_id"],
            "lignes_importees": rows_imported,
            "requirements": requirements_summary,
            "estimate_id": estimate_id,
        }

    except Exception as exc:
        if run_id is not None:
            repo_unified.finish_ingestion_run(
                run_id,
                status="failed",
                rows_extracted=0,
                errors=[str(exc)],
            )
        if file_id is not None:
            repo_unified.update_file_ingestion(file_id, ingestion_status="failed")
        error_text = f"{exc}\n\n{traceback.format_exc()}"
        repo_unified.set_import_failed(import_id, error_text)
        raise


# ---------------------------------------------------------------------------
# Cross-reference: match ligne → fournisseur
# ---------------------------------------------------------------------------


def _match_lignes_to_fournisseurs(
    lignes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attempt to match each ligne's marque to a known fournisseur.

    Uses a lightweight token-overlap heuristic — no LLM calls here.
    """
    from .db import get_connection

    # Load all fournisseur noms + ids into memory (should be small)
    with get_connection() as conn:
        rows = conn.execute("SELECT id, nom FROM fournisseurs").fetchall()
    fournisseurs = [(str(r["id"]), normalize_text(str(r["nom"]))) for r in rows]

    if not fournisseurs:
        return lignes

    enriched = []
    for lg in lignes:
        marque = normalize_text(str(lg.get("marque") or lg.get("brand") or ""))
        designation = normalize_text(str(lg.get("designation") or ""))
        fid = None

        if marque:
            marque_tokens = set(marque.split())
            best_score, best_fid = 0.0, None
            for fournisseur_id, fnom in fournisseurs:
                fnom_tokens = set(fnom.split())
                if not fnom_tokens:
                    continue
                overlap = len(marque_tokens & fnom_tokens) / len(fnom_tokens)
                if overlap > best_score and overlap >= 0.6:
                    best_score = overlap
                    best_fid = fournisseur_id
            fid = best_fid

        enriched.append({**lg, "fournisseur_id": fid})
    return enriched
