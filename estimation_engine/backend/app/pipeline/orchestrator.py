from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..ai.providers import build_structured_service
from ..config import settings
from .. import repo_unified
from ..monitoring.logging import log_event
from ..monitoring.metrics import (
    record_confidence,
    record_phase_duration,
    record_pipeline_metrics,
    record_token_usage,
)
from ..search.normalizer import normalize_search_text
from .classifier import classify_file
from .confidence import score_confidence
from .extractor import extract_data
from .estimation import EstimateConfig, build_preliminary_estimate
from .fusion import fuse_documents


def run_pipeline(
    file_path: str | Path,
    api_key: str | None = None,
    *,
    model: str | None = None,
    persist: bool = False,
    project_id: int | None = None,
) -> dict[str, Any]:
    path = Path(file_path)
    model_name = model or settings.gemini_model
    log_event("pipeline_start", {"file": str(path)})
    record_pipeline_metrics("start", path)

    with record_phase_duration("classification"):
        classification = classify_file(path)
    log_event("classified", {"file": str(path), "classification": classification.to_dict()})

    with record_phase_duration("extraction"):
        extracted = extract_data(path, classification, api_key=api_key, model=model_name)
    log_event("extracted", {"file": str(path), "classification": classification.kind})

    with record_phase_duration("confidence"):
        scored = score_confidence(extracted)
    record_confidence(scored.get("confidence"))
    log_event("scored", {"file": str(path), "confidence": scored.get("confidence")})

    with record_phase_duration("gemini_synthesis"):
        summary = ""
        summary_error: str | None = None
        try:
            service = build_structured_service(api_key=api_key)
            if getattr(service, "api_key", None) or getattr(service, "base_url", None):
                prompt = (
                    "Tu reçois des données structurées déjà extraites d'un dossier BTP. "
                    "Ne ré-extrais pas depuis du texte brut. Synthétise uniquement une identité projet "
                    "et un résumé court, en signalant les champs incertains. Retourne du JSON valide "
                    "avec les clés project_identity, summary, risks, missing_fields.\n\n"
                    f"Données structurées:\n{_json_dump(_summary_payload(scored))}"
                )
                summary = service.generate(prompt, temperature=0.0, max_tokens=2048, json_mode=True)
            if summary:
                record_token_usage("gemini_synthesis", summary)
        except Exception as exc:
            # LLM synthesis enriches the dossier but is not the source of
            # truth for extraction or costing. Keep local deterministic
            # processing usable when an optional provider is unavailable.
            summary_error = str(exc)
            log_event(
                "llm_synthesis_unavailable",
                {"file": str(path), "error": summary_error},
            )
    log_event(
        "llm_synthesized",
        {"file": str(path), "used": bool(summary), "available": summary_error is None},
    )

    with record_phase_duration("fusion"):
        fused = fuse_documents([scored])
    log_event("fused", {"file": str(path)})

    persisted: dict[str, Any] | None = None
    requirements: dict[str, Any] | None = None
    estimate: dict[str, Any] | None = None
    automation: dict[str, Any] | None = None
    if persist:
        with record_phase_duration("database_write"):
            persisted = persist_pipeline_result(path, scored, project_id=project_id)
        with record_phase_duration("requirement_matching"):
            requirements = persist_cps_requirements_for_result(scored, persisted)
        # The synchronous upload path and the asynchronous worker must expose
        # the same automation outcome.  Estimation is exception-isolated so a
        # missing catalogue price never discards the extracted dossier.
        with record_phase_duration("preliminary_estimation"):
            try:
                document_id = (persisted or {}).get("document_id")
                project_id = (
                    repo_unified.get_document_project_id(int(document_id))
                    if document_id is not None
                    else None
                )
                if project_id is not None:
                    devis = scored.get("devis") or {}
                    estimate_config = EstimateConfig(
                        target_currency=str(
                            devis.get("currency")
                            or devis.get("devise")
                            or ""
                        ).strip().upper()
                        or None
                    )
                    automation = repo_unified.run_project_automation(
                        int(project_id),
                        config=estimate_config,
                    )
                    if automation:
                        estimate = automation.get("estimate")
                    else:
                        # Keep the deterministic per-file fallback if the
                        # project disappeared between persistence and refresh.
                        estimate = build_preliminary_estimate(
                            repo_unified.list_project_estimate_lines(int(project_id)),
                            config=estimate_config,
                        )
                        estimate["project_id"] = int(project_id)
                        estimate = repo_unified.create_estimate_run(
                            int(project_id), estimate, config=estimate.get("config")
                        )
            except Exception as exc:
                log_event(
                    "preliminary_estimate_unavailable",
                    {"file": str(path), "error": str(exc)},
                )

    record_pipeline_metrics("end", path)
    return {
        "classification": classification.to_dict(),
        "extracted": scored,
        "summary": summary,
        "summary_error": summary_error,
        "fused": fused,
        "persisted": persisted,
        "requirements": requirements,
        "estimate": estimate,
        "automation": automation,
    }


def persist_pipeline_result(
    file_path: str | Path,
    result: dict[str, Any],
    *,
    project_id: int | None = None,
) -> dict[str, Any]:
    path = Path(file_path)
    file_id = repo_unified.upsert_file_record(
        path,
        original_filename=path.name,
        source_name=path.name,
        ingestion_status="running",
        ocr_used=bool(result.get("ocr_used")),
        ocr_confidence=result.get("ocr_confidence"),
        parse_confidence=float(result.get("confidence") or 0) * 100,
    )
    run_id = repo_unified.start_ingestion_run(
        file_id,
        parser_name=(result.get("extractor") or {}).get("name") or "bunivera_pipeline",
    )
    try:
        canonical = repo_unified.persist_document_from_devise(
            file_id=file_id,
            raw_devis=result.get("devis") or {},
            lignes=result.get("lignes") or [],
            source_file=path.name,
            project_id=project_id,
        )
        repo_unified.finish_ingestion_run(
            run_id,
            status="success",
            rows_extracted=len(result.get("lignes") or []),
            warnings=result.get("confidence_warnings") or [],
        )
        repo_unified.update_file_ingestion(
            file_id,
            ingestion_status="parsed",
            ocr_used=bool(result.get("ocr_used")),
            ocr_confidence=result.get("ocr_confidence"),
            parse_confidence=float(result.get("confidence") or 0) * 100,
        )
        return canonical
    except Exception as exc:
        repo_unified.finish_ingestion_run(run_id, status="failed", errors=[str(exc)])
        repo_unified.update_file_ingestion(file_id, ingestion_status="failed")
        raise


def persist_cps_requirements_for_result(
    result: dict[str, Any],
    persisted: dict[str, Any] | None,
    *,
    dossier_id: str | None = None,
) -> dict[str, Any]:
    if not persisted:
        return {"requirements": 0, "matches": 0}

    document_id = persisted.get("document_id")
    if document_id is None:
        return {"requirements": 0, "matches": 0}

    requirements = extract_cps_requirements_from_result(result)
    match_count = 0
    stored_count = 0
    from ..search.product_search import match_requirement

    for requirement in requirements:
        stored = repo_unified.create_cps_requirement(
            document_id=int(document_id),
            dossier_id=dossier_id,
            designation=requirement["designation"],
            normalized_designation=normalize_search_text(requirement["designation"]),
            quantity=requirement.get("quantity"),
            unit=requirement.get("unit"),
            location=requirement.get("location"),
            confidence=requirement.get("confidence"),
            metadata=requirement.get("metadata") or {},
        )
        stored_count += 1
        if (requirement.get("metadata") or {}).get("matchable", True) is False:
            # Narrative requirements are source-grounded review evidence, not
            # catalogue products. Without an explicit quantity/unit, matching
            # them would create noisy or misleading supplier candidates.
            continue
        requirement_id = str(stored["id"])
        for result_item in match_requirement(requirement, limit=5):
            repo_unified.create_requirement_match(
                requirement_id=requirement_id,
                product_id=result_item.product_id,
                supplier_id=result_item.supplier_id,
                line_item_id=result_item.line_item_id,
                score=result_item.score,
                match_type=result_item.source_type,
                explanation=", ".join(result_item.match_reasons),
                metadata=result_item.model_dump(),
            )
            match_count += 1

    return {"requirements": stored_count, "matches": match_count}


def extract_native_narrative_requirements(file_path: str | Path) -> dict[str, Any]:
    """Extract dossier narrative requirements from native PDF text only.

    This maintenance path deliberately bypasses the normal PDF extractor's
    OCR and LLM stages. It is used to refresh source-grounded CCTP/CPS/RC
    evidence after the bounded native-text parser changes, without changing
    BOQ rows or inventing catalogue matches.
    """
    from ..extractors.devise_pdf import _extract_pages

    path = Path(file_path)
    pages = _extract_pages(path)
    narrative_text = "\n".join(
        f"[Page {page_no}]\n{page_text}"
        for page_no, page_text in enumerate(pages, start=1)
        if str(page_text or "").strip()
    )
    result = {
        "devis": {
            "file": path.name,
            "narrative_text": narrative_text[:100_000],
        },
        "lignes": [],
    }
    requirements = extract_narrative_requirements_from_result(result)
    return {
        "requirements": requirements,
        "page_count": len(pages),
        "native_char_count": sum(len(str(page or "")) for page in pages),
        "native_nonempty_pages": sum(1 for page in pages if str(page or "").strip()),
    }


def extract_cps_requirements_from_result(result: dict[str, Any]) -> list[dict[str, Any]]:
    requirements: list[dict[str, Any]] = []
    seen: set[str] = set()
    base_confidence = _safe_float(result.get("confidence"))
    devis = result.get("devis") or {}
    source_file = _first_text(devis.get("file"), devis.get("source_file"))
    for index, line in enumerate(result.get("lignes") or [], start=1):
        if not isinstance(line, dict):
            continue
        designation = _first_text(
            line.get("designation"),
            line.get("description"),
            line.get("description_raw"),
            line.get("product_name"),
        )
        if not designation or len(normalize_search_text(designation)) < 3:
            continue
        normalized_designation = normalize_search_text(designation)
        seen.add(normalized_designation)
        metadata = {
            "row_no": line.get("row_no") or line.get("numero_ligne") or index,
            "page_no": line.get("page_no") or line.get("source_page"),
            "source": "pipeline_lignes",
        }
        optional_metadata = {
            "line_item_id": line.get("line_item_id"),
            "source_file": line.get("source_file") or source_file,
            "source_span_id": line.get("source_span_id"),
            "source_sheet": line.get("source_sheet"),
            "source_cell_range": line.get("source_cell_range"),
            "source_evidence": line.get("source_evidence"),
        }
        metadata.update({key: value for key, value in optional_metadata.items() if value not in (None, "")})
        requirements.append(
            {
                "designation": designation,
                "quantity": _safe_float(line.get("quantite") or line.get("qty") or line.get("quantity")),
                "unit": _first_text(line.get("unite"), line.get("unit"), line.get("unit_code")),
                "location": _first_text(line.get("localisation"), line.get("location"), line.get("chapitre")),
                "confidence": _safe_float(line.get("confidence")) or base_confidence,
                "metadata": metadata,
            }
        )
    for narrative in extract_narrative_requirements_from_result(result):
        normalized_designation = normalize_search_text(narrative["designation"])
        if normalized_designation in seen:
            continue
        seen.add(normalized_designation)
        requirements.append(narrative)
    return requirements


def extract_narrative_requirements_from_result(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract bounded, source-grounded review items from native PDF text.

    Narrative RC/CCTP/CPS text often contains useful obligations even when it
    has no table rows. These items deliberately have no quantity/unit and are
    marked non-matchable so they cannot become invented catalogue prices.
    """
    devis = result.get("devis") or {}
    source_file = _first_text(devis.get("file"), devis.get("source_file")) or ""
    raw_text = str(devis.get("narrative_text") or devis.get("raw_text_excerpt") or "")
    if not source_file or not raw_text:
        return []

    normalized_file = normalize_search_text(source_file)
    normalized_text = normalize_search_text(raw_text[:20000])
    kind = _narrative_document_kind(normalized_file, normalized_text)
    if kind is None:
        return []

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, int | None]] = set()
    page_candidate_counts: dict[int | None, int] = {}
    max_candidates = 200 if kind in {"cctp", "cps"} else 50
    per_page_limit = 12 if kind in {"cctp", "cps"} else 50
    for page_no, raw_line in _coalesce_narrative_lines(_narrative_page_lines(raw_text)):
        line = re.sub(r"\s+", " ", raw_line).strip(" \t-•")
        if not _usable_narrative_line(line):
            continue
        if line and line[0].islower() and not raw_line.lstrip().startswith(("-", "•")):
            # A lowercase line is usually the continuation of a wrapped PDF
            # sentence; without adjacent-line reconstruction it is not safe
            # to expose it as a standalone requirement.
            continue
        if re.search(r"\.{3,}\s*\d+\s*$", line):
            continue
        normalized_line = normalize_search_text(line)
        if _is_narrative_noise(normalized_line):
            continue

        section_match = re.match(r"^(\d+(?:\.\d+){1,4})\s+(.{6,220})$", line)
        is_section = bool(section_match and _usable_section_title(section_match.group(2)))
        is_keyword_line = _is_narrative_keyword_line(normalized_line, kind) or _is_narrative_technical_line(normalized_line)
        has_explicit_technical_value = _has_explicit_technical_value(line)
        is_bullet = raw_line.lstrip().startswith(("-", "•"))
        if kind == "rc":
            keep = is_keyword_line
            requirement_type = "administrative"
        else:
            # CCTP/CPS clauses frequently state a technical value without a
            # trigger verb (for example ``NF EN 14411 - 10 mm`` in a table
            # continuation). Keep those source lines so they can be linked to
            # the corresponding BOQ row instead of silently disappearing.
            keep = is_section or is_keyword_line or has_explicit_technical_value or (is_bullet and is_keyword_line)
            requirement_type = "technical" if (is_keyword_line or has_explicit_technical_value) else "section"
        if not keep:
            continue

        key = (normalized_line, page_no)
        if key in seen:
            continue
        if page_candidate_counts.get(page_no, 0) >= per_page_limit:
            continue
        seen.add(key)
        page_candidate_counts[page_no] = page_candidate_counts.get(page_no, 0) + 1
        candidates.append(
            {
                "designation": line,
                "quantity": None,
                "unit": None,
                "location": f"page {page_no}" if page_no is not None else None,
                "confidence": 0.68 if is_keyword_line else 0.62,
                "metadata": {
                    "source": "narrative_text",
                    "source_file": source_file,
                    "source_page": page_no,
                    "evidence_text": line,
                    "document_kind": kind,
                    "requirement_type": requirement_type,
                    "technical_attributes": _extract_narrative_attributes(line),
                    "matchable": False,
                },
            }
        )
        if len(candidates) >= max_candidates:
            break
    return candidates


def _narrative_document_kind(source_file: str, normalized_text: str) -> str | None:
    if (
        re.search(r"\breglement(?:ation)?(?: de| des)? consultation\b", source_file)
        or re.search(r"\brc\b", source_file)
        or "reglement de consultation" in normalized_text
    ):
        return "rc"
    if "cctp" in source_file or "cahier des clauses techniques" in normalized_text:
        return "cctp"
    if "cps" in source_file or "cahier des prescriptions" in normalized_text:
        return "cps"
    return None


def _narrative_page_lines(raw_text: str) -> list[tuple[int | None, str]]:
    page_marker = re.compile(r"\[?\s*page\s+(\d+)\s*\]?", re.IGNORECASE)
    page_no: int | None = None
    output: list[tuple[int | None, str]] = []
    for raw_line in raw_text.splitlines():
        marker = page_marker.search(raw_line)
        line = raw_line
        if marker:
            page_no = int(marker.group(1))
            line = raw_line[marker.end():]
        if line.strip():
            output.append((page_no, line))
    return output


def _coalesce_narrative_lines(lines: list[tuple[int | None, str]]) -> list[tuple[int | None, str]]:
    """Join wrapped same-page sentences without crossing page boundaries."""
    output: list[tuple[int | None, str]] = []
    for page_no, line in lines:
        cleaned = re.sub(r"\s+", " ", line).strip()
        if not cleaned:
            continue
        if output and page_no == output[-1][0] and cleaned[:1].islower():
            previous = output[-1][1].rstrip()
            if previous and previous[-1] not in ".?!:;" and len(previous) + len(cleaned) + 1 <= 320:
                output[-1] = (page_no, f"{previous} {cleaned}")
                continue
        output.append((page_no, cleaned))
    return output


def _usable_narrative_line(line: str) -> bool:
    if len(line) < 20 or len(line) > 260:
        return False
    if re.fullmatch(r"[\W_]+", line):
        return False
    normalized = normalize_search_text(line)
    if len(normalized.split()) < 4 and not any(
        marker in normalized
        for marker in ("date limite", "visite", "duree", "delai", "validite", "unite monetaire")
    ):
        return False
    return True


def _is_narrative_noise(normalized_line: str) -> bool:
    return normalized_line.startswith(
        (
            "filename ",
            "title ",
            "author ",
            "producer ",
            "page ",
            "sommaire ",
        )
    )


def _usable_section_title(title: str) -> bool:
    normalized = normalize_search_text(title)
    if len(normalized) < 6 or _is_narrative_noise(normalized):
        return False
    return not bool(re.fullmatch(r"[\d\s./-]+", normalized))


def _is_narrative_keyword_line(normalized_line: str, kind: str) -> bool:
    common = (
        "devra",
        "doit",
        "sera",
        "comprend",
        "fourniture et pose",
        "conforme",
        "norme",
        "dtu",
        "y compris",
    )
    if kind == "rc":
        return any(
            marker in normalized_line
            for marker in (
                "date limite",
                "duree",
                "delai",
                "validite",
                "unite monetaire",
                "visite",
                "candidature",
                "offre",
                "documents",
                "criteres",
                "modalites",
            )
        )
    return any(marker in normalized_line for marker in common)


def _is_narrative_technical_line(normalized_line: str) -> bool:
    """Detect source-grounded technical statements missed by verb-only rules."""
    return any(
        marker in normalized_line
        for marker in (
            "exigence", "caracteristique", "specification", "epaisseur", "diametre",
            "dimension", "resistance", "classe", "performance", "essai", "controle",
            "garantie", "protection", "fabrication", "execution", "fourniture",
            "conformite", "certificat", "document technique", "fiche technique",
            "pression", "tension", "puissance", "debit", "temperature",
        )
    )


def _has_explicit_technical_value(line: str) -> bool:
    """Detect a concrete specification even when the sentence has no verb."""
    normalized = normalize_search_text(line)
    return bool(
        re.search(
            r"\b(?:nf|en|iso|dtu|nm|iec|ce|dn|pn|ip)\s*[-/]?\s*\d[\w./-]*",
            normalized,
            re.IGNORECASE,
        )
        or re.search(
            r"\b\d+(?:[.,]\d+)?\s*(?:mm|cm|m2|m3|kg|kw|kv|v|a|bar|°c|%)\b",
            normalized,
            re.IGNORECASE,
        )
        or re.search(r"\b(?:classe|type|modele|serie|diametre|epaisseur|pression)\s*[:=]?\s*[a-z0-9]", normalized, re.IGNORECASE)
    )


def _extract_narrative_attributes(line: str) -> dict[str, list[str]]:
    """Extract explicit technical tokens; never infer missing values."""
    standards = sorted(
        set(re.findall(
            r"\b(?:NF|EN|ISO|DTU|NM|IEC|CE)\s*(?:[A-Z]{1,5}\s*)?\d[\w./-]*",
            line,
            re.IGNORECASE,
        )),
        key=str.lower,
    )
    dimensions = sorted(
        set(re.findall(
            r"\b\d+(?:[.,]\d+)?\s*(?:mm|cm|m2|m²|m3|m³|kg|kw|kv|v|a|bar|°c|%)\b",
            line,
            re.IGNORECASE,
        )),
        key=str.lower,
    )
    normalized = normalize_search_text(line)
    materials = sorted(
        {
            marker
            for marker in (
                "pvc", "polyethylene", "polypropylene", "acier", "inox", "aluminium",
                "cuivre", "beton", "mortier", "ceramique", "gres", "verre", "bois",
                "bitume", "membrane", "caoutchouc", "platre", "peinture",
            )
            if marker in normalized
        }
    )
    technical_terms = sorted(
        {
            marker
            for marker in (
                "etanche", "autoprotege", "resistance", "classe", "protection", "isolation",
                "ventilation", "desenfumage", "plomberie", "electricite", "climatisation",
                "fourniture et pose", "certificat de conformite", "fiche technique",
            )
            if marker in normalized
        }
    )
    return {
        "standards": standards,
        "dimensions_or_limits": dimensions,
        "materials": materials,
        "technical_terms": technical_terms,
    }


def _summary_payload(scored: dict[str, Any]) -> dict[str, Any]:
    return {
        "devis": scored.get("devis"),
        "line_count": len(scored.get("lignes") or []),
        "sample_lines": (scored.get("lignes") or [])[:25],
        "confidence": scored.get("confidence"),
        "review_required": scored.get("review_required"),
        "extractor": scored.get("extractor"),
    }


def _json_dump(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, default=str)


def _first_text(*values: Any) -> str | None:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return None


def _safe_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
