"""Deterministic preliminary construction estimate from persisted line items.

This module deliberately prices only from catalogue matches returned by the
existing search engine. It never invents a price, currency conversion or
technical compatibility claim.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from collections import Counter
from typing import Any, Callable, Iterable
import unicodedata

from ..search.normalizer import normalize_search_text
from ..search.product_search import match_requirement


UNIT_ALIASES = {
    "u": "u",
    "un": "u",
    "unit": "u",
    "unite": "u",
    "pièce": "u",
    "piece": "u",
    "pcs": "u",
    "pc": "u",
    "m": "m",
    "ml": "m",
    "m.l": "m",
    "m2": "m2",
    "m²": "m2",
    "m2.0": "m2",
    "m3": "m3",
    "m³": "m3",
    "kg": "kg",
    "l": "l",
    "lot": "lot",
    "forfait": "forfait",
    "ft": "forfait",
}

# Pricing is intentionally split between supplier-product evidence and a
# future construction-work ratebook.  A BOQ line such as ``terrassement`` or
# ``béton armé`` must not be treated as a missing catalogue product: it needs
# an approved work rate with its own unit basis and provenance.  This classifier
# only labels the review scope; it never creates a price or changes matching
# safety gates.
CONSTRUCTION_WORK_MARKERS = (
    "terrassement",
    "excavation",
    "fouille",
    "remblai",
    "deblai",
    "decapage",
    "nivellement",
    "beton",
    "betonnage",
    "maconnerie",
    "coffrage",
    "ferraillage",
    "dallage",
    "demolition",
    "chape",
    "enduit",
    "revetement",
    "peinture",
    "voirie",
    "assainissement",
    "caniveau",
    "bordure",
    "pose",
    "installation",
    "mise en oeuvre",
    "fourniture et pose",
    "main d oeuvre",
    "main-d oeuvre",
    "labor",
    "earthwork",
    "backfill",
    "concrete",
    "masonry",
    "formwork",
    "reinforcement",
    "demolition",
    "etancheite",
    "arase etanche",
)

CONSTRUCTION_SERVICE_MARKERS = (
    "bureau d etude",
    "prestation",
    "nettoyage",
    "inspection",
    "realisation des travaux",
    "travaux",
    "mise en decharge",
    "repose",
    "doe",
    "etat avant travaux",
    "etat apres travaux",
)


def pricing_scope_for_line(
    designation: Any,
    line_type: Any = "product",
    unit: Any = None,
) -> str:
    """Return the evidence scope required to price a line safely.

    This is a routing label only.  Supplier catalogue matching remains the
    only automatic product path, while construction work remains explicitly
    unpriced until an approved work-rate source exists.
    """
    normalized = normalize_search_text(str(designation or "")).strip()
    normalized_line_type = str(line_type or "product").strip().lower()
    normalized_unit = normalize_unit(unit)
    if normalized_line_type in {"service", "work", "labor", "labour"}:
        return "construction_work_ratebook"
    if any(marker in normalized for marker in CONSTRUCTION_SERVICE_MARKERS):
        return "construction_work_ratebook"
    if any(marker in normalized for marker in CONSTRUCTION_WORK_MARKERS):
        # Work scopes are normally measured in these BOQ units.  Keep a
        # product-like line without a measurement unit in the catalogue scope
        # unless the description itself explicitly says work/installation.
        if normalized_unit in {"m", "m2", "m3", "kg", "forfait", "lot", "u"}:
            return "construction_work_ratebook"
        if any(marker in normalized for marker in ("pose", "installation", "fourniture et pose", "mise en oeuvre")):
            return "construction_work_ratebook"
    return "supplier_catalogue"


@dataclass(frozen=True)
class EstimateConfig:
    target_currency: str | None = None
    labor_pct: Decimal = Decimal("0")
    transport_pct: Decimal = Decimal("0")
    overhead_pct: Decimal = Decimal("0")
    margin_pct: Decimal = Decimal("0")
    # A low lexical score is useful for surfacing review candidates, but is
    # not strong enough to become an automatic price. Keep the default
    # conservative; callers may lower it explicitly for a controlled review.
    min_match_score: float = 40.0


def normalize_unit(value: Any) -> str | None:
    text = str(value or "").strip().lower().replace(" ", "")
    text = text.replace("\u00b2", "2").replace("\u00b3", "3")
    text = "".join(
        char
        for char in unicodedata.normalize("NFKD", text)
        if not unicodedata.combining(char)
    )
    if not text:
        return None
    return UNIT_ALIASES.get(text, text)


def decompose_construction_work_rate(
    quantity: Decimal | float | int,
    output_unit: str | None,
    components: Iterable[dict[str, Any]],
    *,
    target_currency: str | None = None,
) -> dict[str, Any]:
    """Calculate a work rate only from explicit, source-backed components.

    Each component must provide a positive consumption coefficient per output
    unit, a positive HT unit price, currency, and either a source file or URL
    plus an explicit price basis. This keeps material, labour and equipment
    evidence separate while allowing the estimate to expose one installed
    unit rate. No productivity or pack conversion is inferred here.
    """
    try:
        output_quantity = _decimal(quantity)
    except Exception:
        output_quantity = None
    if output_quantity is None or output_quantity <= 0:
        return {"status": "unresolved", "reason": "invalid_work_quantity"}

    rows: list[dict[str, Any]] = []
    currencies: set[str] = set()
    for raw in components:
        component = dict(raw or {})
        kind = str(component.get("kind") or component.get("type") or "").strip().lower()
        if kind not in {"material", "labor", "labour", "equipment"}:
            return {"status": "unresolved", "reason": "work_component_kind_missing"}
        if kind == "labour":
            kind = "labor"
        coefficient = _decimal(
            component.get("quantity_per_output")
            if component.get("quantity_per_output") not in (None, "")
            else component.get("consumption_coefficient", component.get("coefficient"))
        )
        unit_price = _decimal(component.get("unit_price_ht", component.get("price_ht")))
        currency = _clean_currency(component.get("currency") or component.get("currency_code"))
        source_file = str(component.get("source_file") or "").strip()
        source_url = str(component.get("source_url") or "").strip()
        price_basis = str(component.get("price_basis") or component.get("source_basis") or "").strip().lower()
        if coefficient is None or coefficient <= 0:
            return {"status": "unresolved", "reason": "work_component_coefficient_missing"}
        if unit_price is None or unit_price <= 0:
            return {"status": "unresolved", "reason": "work_component_price_missing"}
        if not currency:
            return {"status": "unresolved", "reason": "work_component_currency_missing"}
        if not (source_file or source_url):
            return {"status": "unresolved", "reason": "work_component_provenance_missing"}
        if not price_basis:
            return {"status": "unresolved", "reason": "work_component_price_basis_missing"}
        if target_currency and currency != target_currency.upper():
            return {"status": "unresolved", "reason": "work_component_currency_incompatible"}
        currencies.add(currency)
        component_total = _money(output_quantity * coefficient * unit_price)
        rows.append(
            {
                "kind": kind,
                "description": component.get("description") or component.get("designation"),
                "input_unit": normalize_unit(component.get("input_unit") or component.get("unit")),
                "quantity_per_output": float(coefficient),
                "unit_price_ht": float(_money(unit_price)),
                "currency": currency,
                "total_ht": float(component_total),
                "price_basis": price_basis,
                "source_file": source_file or None,
                "source_url": source_url or None,
                "source_page": component.get("source_page"),
                "source_row": component.get("source_row"),
                "productivity": component.get("productivity"),
            }
        )

    if not rows or len(currencies) != 1:
        return {"status": "unresolved", "reason": "work_component_currency_missing"}
    unit_rate = _money(sum(Decimal(str(row["quantity_per_output"])) * Decimal(str(row["unit_price_ht"])) for row in rows))
    line_total = _money(output_quantity * unit_rate)
    return {
        "status": "priced",
        "output_unit": normalize_unit(output_unit),
        "currency": next(iter(currencies)),
        "unit_rate_ht": float(unit_rate),
        "line_total_ht": float(line_total),
        "components": rows,
    }


def build_preliminary_estimate(
    lines: Iterable[dict[str, Any]],
    *,
    config: EstimateConfig | None = None,
    matcher: Callable[..., list[Any]] = match_requirement,
    blocked_line_item_ids: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """Build a preliminary estimate and explain every unpriced line.

    ``blocked_line_item_ids`` is used by dossier-level safety checks.  A
    quantity/unit contradiction between source documents is an exception for
    an estimator to resolve; it must not be silently priced by whichever
    source happened to be processed first.
    """
    config = config or EstimateConfig()
    blocked_ids = {
        str(value)
        for value in (blocked_line_item_ids or [])
        if value not in (None, "")
    }
    rows: list[dict[str, Any]] = []
    eligible_count = 0
    auto_priced_count = 0
    review_approved_count = 0
    priced_count = 0
    subtotal = Decimal("0.00")
    warnings: list[str] = []

    for raw in lines:
        line = dict(raw)
        line_type = str(line.get("line_type") or "product").lower()
        designation = str(
            line.get("description_raw")
            or line.get("designation")
            or line.get("description")
            or ""
        ).strip()
        if line_type in {"note", "subtotal", "total", "header"}:
            continue
        if not designation:
            rows.append(_unpriced_row(line, designation, "missing_description"))
            continue

        eligible_count += 1
        quantity = _decimal(line.get("quantity", line.get("quantite")))
        unit = normalize_unit(line.get("unit_code", line.get("unit", line.get("unite"))))
        line_pricing_scope = pricing_scope_for_line(designation, line_type, unit)
        query = " ".join(
            str(part).strip()
            for part in (
                designation,
                line.get("item_ref"),
                line.get("brand"),
                line.get("manufacturer"),
            )
            if str(part or "").strip()
        )
        if quantity is None or quantity <= 0:
            rows.append(_unpriced_row(
                line,
                designation,
                "missing_or_invalid_quantity",
                unit=unit,
                pricing_scope=line_pricing_scope,
            ))
            continue

        if str(line.get("line_item_id")) in blocked_ids:
            rows.append(_unpriced_row(
                line,
                designation,
                "cross_document_conflict_requires_review",
                unit=unit,
                pricing_scope=line_pricing_scope,
            ))
            continue

        approved_selection, approved_selection_error = _approved_price_selection(line, designation, unit)
        if approved_selection_error:
            # A stale or malformed human selection must not silently fall back
            # to a different product after a re-run. Keep the line visible for
            # review and require a new explicit decision.
            rows.append(
                _unpriced_row(
                    line,
                    designation,
                    approved_selection_error,
                    unit=unit,
                    pricing_scope="approved_supplier_selection",
                )
            )
            continue

        if approved_selection is not None:
            candidates = [_approved_selection_candidate(approved_selection)]
            match_requirement_text = ""
        else:
            try:
                candidates = matcher(
                    {"designation": query, "quantity": float(quantity), "unit": unit},
                    limit=5,
                    supplier_only=True,
                    include_unit=False,
                    include_historical_quotes=True,
                    include_construction_work_rates=(line_pricing_scope == "construction_work_ratebook"),
                )
            except Exception as exc:
                warnings.append(f"Matching failed for line {line.get('line_item_id') or designation[:40]}: {exc}")
                rows.append(_unpriced_row(
                    line,
                    designation,
                    "matching_failed",
                    unit=unit,
                    pricing_scope=line_pricing_scope,
                ))
                continue
            match_requirement_text = designation

        candidate, rejection, alternatives, price_conversion = _select_priced_candidate(
            candidates,
            line_unit=unit,
            target_currency=config.target_currency,
            min_score=(0.0 if approved_selection else config.min_match_score),
            required_pricing_scope=None if approved_selection else line_pricing_scope,
            # A prior human approval already passed the explicit review gate.
            # The fingerprint check above prevents the approval from being
            # reused after the reviewed designation/unit changes.
            requirement_text=match_requirement_text,
        )
        if candidate is None:
            rows.append(
                _unpriced_row(
                    line,
                    designation,
                    rejection or "no_priced_match",
                    unit=unit,
                    candidate_alternatives=alternatives,
                    pricing_scope=(
                        "approved_supplier_selection"
                        if approved_selection
                        else line_pricing_scope
                    ),
                )
            )
            continue

        source_price = _decimal(_candidate_value(candidate, "price"))
        price = (
            price_conversion.get("normalized_price")
            if price_conversion
            else source_price
        )
        currency = _clean_currency(_candidate_value(candidate, "currency"))
        if price is None or price <= 0:
            rows.append(_unpriced_row(
                line,
                designation,
                "candidate_has_no_valid_price",
                unit=unit,
                pricing_scope=("approved_supplier_selection" if approved_selection else line_pricing_scope),
            ))
            continue
        cost_breakdown = None
        if str(_candidate_value(candidate, "source_type") or "") == "construction_work_rate":
            cost_breakdown = _candidate_work_rate_breakdown(
                candidate,
                quantity=quantity,
                output_unit=unit,
                target_currency=config.target_currency,
            )
            if cost_breakdown.get("status") != "priced":
                rows.append(
                    _unpriced_row(
                        line,
                        designation,
                        str(cost_breakdown.get("reason") or "work_rate_decomposition_unresolved"),
                        unit=unit,
                        candidate_alternatives=alternatives,
                        pricing_scope=line_pricing_scope,
                    )
                )
                continue
        # Persist the normalized unit price at the same monetary precision as
        # the estimate line total. The original catalogue price remains
        # available separately for auditability.
        price = _money(price)

        total = _money(quantity * price)
        subtotal += total
        if approved_selection:
            review_approved_count += 1
        else:
            auto_priced_count += 1
        priced_count += 1
        automation_status = "review_approved" if approved_selection else "auto_priced"
        selection_warnings = ["human_approved_price_selection"] if approved_selection else []
        score = float(_candidate_value(candidate, "score") or 0)
        candidate_pricing_scope = _candidate_pricing_scope(candidate)
        rows.append(
            {
                "line_item_id": line.get("line_item_id"),
                "designation": designation,
                "quantity": float(quantity),
                "unit_code": unit,
                "unit_price_ht": float(price),
                "source_price_ht": float(source_price) if source_price is not None else None,
                "source_price_unit": (
                    price_conversion.get("source_price_unit")
                    if price_conversion
                    else normalize_unit(_candidate_value(candidate, "unit"))
                ),
                "conversion_factor": (
                    float(price_conversion["conversion_factor"])
                    if price_conversion and price_conversion.get("conversion_factor") is not None
                    else 1.0
                ),
                "conversion_note": price_conversion.get("note") if price_conversion else None,
                "currency": currency,
                "line_total_ht": float(total),
                "automation_status": automation_status,
                "review_status": "approved" if approved_selection else "pending",
                "reviewed_by": approved_selection.get("reviewer_id") if approved_selection else None,
                "reviewed_at": approved_selection.get("approved_at") if approved_selection else None,
                "review_note": approved_selection.get("reason") if approved_selection else None,
                "pricing_scope": (
                    "approved_supplier_selection"
                    if approved_selection
                    else candidate_pricing_scope
                ),
                "pricing_kind": _candidate_pricing_kind(candidate),
                "product_id": _candidate_value(candidate, "product_id"),
                "supplier_id": _candidate_value(candidate, "supplier_id"),
                "supplier_name": _candidate_value(candidate, "supplier_name"),
                "source_file": _candidate_raw_value(candidate, "source_file") or line.get("source_file"),
                "price_source_row": _candidate_raw_value(candidate, "source_row"),
                "price_source_name": _candidate_raw_value(candidate, "source_file"),
                "source_page": line.get("page_no"),
                "source_row": line.get("row_no"),
                "source_span_id": line.get("source_span_id"),
                "source_sheet": line.get("source_sheet"),
                "source_cell_range": line.get("source_cell_range"),
                "source_evidence": line.get("source_evidence"),
                "source_url": _candidate_source_url(candidate),
                "price_valid_until": _candidate_validity_date(candidate),
                "price_basis": _candidate_price_basis(candidate),
                "candidate_alternatives": [],
                "match_score": score,
                "match_reasons": list(_candidate_value(candidate, "match_reasons") or []),
                "warnings": selection_warnings,
                "cost_breakdown": cost_breakdown,
            }
        )

    cost_factor = Decimal("1") + (
        config.labor_pct + config.transport_pct + config.overhead_pct
    ) / Decimal("100")
    total_cost = _money(subtotal * cost_factor) if priced_count else None
    margin_factor = Decimal("1") - config.margin_pct / Decimal("100")
    total_sell = None
    if total_cost is not None and margin_factor > 0:
        total_sell = _money(total_cost / margin_factor)
    elif config.margin_pct >= 100:
        warnings.append("Margin must be below 100%; selling total withheld.")

    currencies = {row.get("currency") for row in rows if row.get("currency")}
    if len(currencies) > 1:
        warnings.append("Multiple currencies present; totals must not be compared without approved FX rates.")
        subtotal = None
        total_cost = None
        total_sell = None

    unpriced_reason_counts: Counter[str] = Counter()
    for row in rows:
        if row.get("automation_status") in {"auto_priced", "review_approved"}:
            continue
        reasons = row.get("warnings") or []
        if isinstance(reasons, str):
            reasons = [reasons]
        reasons = [str(reason).strip() for reason in reasons if str(reason).strip()]
        for reason in reasons or ["unresolved_without_reason"]:
            unpriced_reason_counts[reason] += 1

    return {
        "status": "preliminary" if rows else "empty",
        "currency": config.target_currency or (next(iter(currencies)) if len(currencies) == 1 else None),
        "lines": rows,
        "subtotal_ht": float(subtotal) if priced_count and subtotal is not None else None,
        "total_cost_ht": float(total_cost) if total_cost is not None else None,
        "total_sell_ht": float(total_sell) if total_sell is not None else None,
        "price_coverage": round(priced_count / eligible_count, 4) if eligible_count else 0.0,
        "auto_processed_ratio": round(auto_priced_count / eligible_count, 4) if eligible_count else 0.0,
        "eligible_line_count": eligible_count,
        "auto_priced_line_count": auto_priced_count,
        "review_approved_line_count": review_approved_count,
        "priced_line_count": priced_count,
        "warnings": warnings,
        "pricing_scope_counts": dict(
            Counter(row.get("pricing_scope") or "unclassified" for row in rows)
        ),
        "unpriced_reason_counts": dict(unpriced_reason_counts),
        "cost_breakdown_line_count": sum(1 for row in rows if row.get("cost_breakdown")),
        "config": {
            "labor_pct": float(config.labor_pct),
            "transport_pct": float(config.transport_pct),
            "overhead_pct": float(config.overhead_pct),
            "margin_pct": float(config.margin_pct),
            "min_match_score": config.min_match_score,
        },
    }


def build_pricing_gap_inventory(estimate: dict[str, Any]) -> dict[str, Any]:
    """Return every unresolved line and the evidence source it needs next."""
    lines = list(estimate.get("lines") or [])
    def _first_reason(line: dict[str, Any]) -> str:
        reasons = line.get("warnings")
        if reasons in (None, ""):
            reasons = line.get("warnings_json")
        if isinstance(reasons, str):
            try:
                reasons = json.loads(reasons)
            except (TypeError, ValueError, json.JSONDecodeError):
                reasons = [reasons]
        if not isinstance(reasons, list):
            reasons = [reasons] if reasons not in (None, "") else []
        return next((str(reason).strip() for reason in reasons if str(reason).strip()), "unresolved_without_reason")

    gaps = [
        {
            "line_item_id": line.get("line_item_id"),
            "designation": line.get("designation"),
            "quantity": line.get("quantity"),
            "unit": line.get("unit_code"),
            "pricing_scope": line.get("pricing_scope") or "unclassified",
            "reason": _first_reason(line),
            "source_file": line.get("source_file"),
            "source_page": line.get("source_page"),
            "source_row": line.get("source_row"),
            "candidate_alternatives": line.get("candidate_alternatives") or [],
        }
        for line in lines
        if line.get("automation_status") not in {"auto_priced", "review_approved"}
    ]
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for gap in gaps:
        key = (str(gap["pricing_scope"]), str(gap["reason"]))
        group = groups.setdefault(
            key,
            {
                "pricing_scope": key[0],
                "reason": key[1],
                "count": 0,
                "units": set(),
                "source_targets": [],
            },
        )
        group["count"] += 1
        if gap.get("unit"):
            group["units"].add(gap["unit"])
    for group in groups.values():
        scope = group["pricing_scope"]
        group["units"] = sorted(group["units"])
        group["source_targets"] = (
            ["licensed Morocco construction-work ratebook or confirmed work quote"]
            if scope == "construction_work_ratebook"
            else ["supplier catalogue or confirmed supplier quote"]
            if scope == "supplier_catalogue"
            else ["estimator-approved source selection"]
        )
    return {
        "eligible_line_count": int(estimate.get("eligible_line_count") or 0),
        "priced_line_count": int(estimate.get("priced_line_count") or 0),
        "unpriced_line_count": len(gaps),
        "price_coverage": estimate.get("price_coverage") or 0.0,
        "groups": sorted(groups.values(), key=lambda item: (item["pricing_scope"], item["reason"])),
        "items": gaps,
    }


def _select_priced_candidate(
    candidates: Iterable[Any],
    *,
    line_unit: str | None,
    target_currency: str | None,
    min_score: float,
    requirement_text: str = "",
    required_pricing_scope: str | None = "supplier_catalogue",
) -> tuple[Any | None, str | None, list[dict[str, Any]], dict[str, Any] | None]:
    saw_candidate = False
    saw_price = False
    saw_technical_rejection = False
    saw_price_basis_rejection = False
    saw_scope_rejection = False
    saw_expired_price = False
    alternatives: list[dict[str, Any]] = []
    for candidate in candidates:
        # The search layer intentionally broadens retrieval so it can find
        # sparse catalogue evidence. Before exposing a result to an
        # estimator, discard rows whose only evidence is a weak overlap on a
        # common word. Otherwise a line such as ``Tube PPR`` can show a
        # sanitary fixture merely because both descriptions contain ``tube``.
        if requirement_text and not _candidate_relevance_proven(requirement_text, candidate):
            continue
        saw_candidate = True
        source_type = str(_candidate_value(candidate, "source_type") or "")
        if source_type and source_type not in {"supplier_product", "historical_quote", "construction_work_rate"}:
            alternatives.append(_candidate_alternative(candidate, "unsupported_pricing_source"))
            continue
        score = float(_candidate_value(candidate, "score") or 0)
        if score < min_score:
            alternatives.append(_candidate_alternative(candidate, "below_min_match_score"))
            continue
        price = _decimal(_candidate_value(candidate, "price"))
        if price is None or price <= 0:
            alternatives.append(_candidate_alternative(candidate, "no_positive_price"))
            continue
        saw_price = True
        validity_date = _candidate_validity_date(candidate)
        if validity_date is not None and validity_date < date.today().isoformat():
            saw_expired_price = True
            alternatives.append(_candidate_alternative(candidate, "price_expired"))
            continue
        product_unit = normalize_unit(_candidate_value(candidate, "unit"))
        price_conversion = _price_conversion(candidate, line_unit=line_unit, price=price)
        if price_conversion is None:
            alternatives.append(_candidate_alternative(candidate, "unit_incompatible"))
            continue
        currency = _clean_currency(_candidate_value(candidate, "currency"))
        if not currency:
            alternatives.append(_candidate_alternative(candidate, "currency_missing"))
            continue
        if target_currency and currency and currency != target_currency.upper():
            alternatives.append(_candidate_alternative(candidate, "currency_incompatible"))
            continue
        if target_currency and not currency:
            alternatives.append(_candidate_alternative(candidate, "currency_missing"))
            continue
        price_basis = _candidate_price_basis(candidate)
        if price_basis and price_basis not in {
            "supplier_listed_ht", "approved_quote_ht", "historical_quote_ht",
            "installed_work_rate_ht", "installed_work_ht", "labor_rate_ht",
        }:
            saw_price_basis_rejection = True
            alternatives.append(_candidate_alternative(candidate, "price_basis_unverified"))
            continue
        candidate_scope = _candidate_pricing_scope(candidate)
        allowed_scopes = (
            None
            if required_pricing_scope is None
            else (
                {"construction_work_ratebook"}
                if required_pricing_scope == "construction_work_ratebook"
                else {"supplier_catalogue", "historical_quote_ratebook"}
            )
        )
        if allowed_scopes is not None and candidate_scope not in allowed_scopes:
            saw_scope_rejection = True
            alternatives.append(_candidate_alternative(candidate, "pricing_scope_incompatible"))
            continue
        if not _technical_compatibility_proven(requirement_text, candidate):
            saw_technical_rejection = True
            alternatives.append(_candidate_alternative(candidate, "technical_compatibility_unproven"))
            continue
        return candidate, None, alternatives[:5], price_conversion
    if saw_technical_rejection:
        return None, "technical_compatibility_unproven", alternatives[:5], None
    if saw_price_basis_rejection:
        return None, "price_basis_unverified", alternatives[:5], None
    if saw_scope_rejection:
        return None, "pricing_scope_incompatible", alternatives[:5], None
    if saw_expired_price:
        return None, "price_expired", alternatives[:5], None
    if saw_price and line_unit:
        return None, "no_unit_and_currency_compatible_match", alternatives[:5], None
    if saw_candidate:
        return None, "no_confident_priced_match", alternatives[:5], None
    return None, "no_catalogue_match", alternatives[:5], None


def _price_conversion(
    candidate: Any,
    *,
    line_unit: str | None,
    price: Decimal,
) -> dict[str, Any] | None:
    """Return an explicit price normalization, or reject the unit mapping.

    A catalogue price may be for a pack/roll while a BOQ line is expressed in
    the covered unit. Conversion is allowed only when the catalogue preserves
    both a positive pack quantity and an explicit pack unit. No common-pack
    assumption is made from a designation such as ``roll`` alone.
    """
    product_unit = normalize_unit(_candidate_value(candidate, "unit"))
    if not line_unit:
        return {
            "normalized_price": price,
            "source_price_unit": product_unit,
            "conversion_factor": Decimal("1"),
            "note": None,
        }
    if product_unit == line_unit:
        return {
            "normalized_price": price,
            "source_price_unit": product_unit,
            "conversion_factor": Decimal("1"),
            "note": None,
        }
    if not line_unit or not product_unit:
        return None

    specs = _candidate_specifications(candidate)
    pack_unit = normalize_unit(specs.get("pack_unit"))
    pack_quantity = _decimal(specs.get("pack_quantity"))
    if pack_unit != line_unit or pack_quantity is None or pack_quantity <= 0:
        return None

    factor = Decimal("1") / pack_quantity
    return {
        "normalized_price": price * factor,
        "source_price_unit": product_unit,
        "conversion_factor": factor,
        "note": f"1 {product_unit} = {pack_quantity} {pack_unit} (explicit catalogue pack evidence)",
    }


def _candidate_specifications(candidate: Any) -> dict[str, Any]:
    raw = _candidate_value(candidate, "raw")
    if not isinstance(raw, dict):
        return {}
    specs = raw.get("specifications")
    if isinstance(specs, str):
        try:
            specs = json.loads(specs)
        except (TypeError, ValueError, json.JSONDecodeError):
            specs = None
    if isinstance(specs, dict):
        return specs
    details = raw.get("details")
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except (TypeError, ValueError, json.JSONDecodeError):
            details = None
    if isinstance(details, dict):
        nested = details.get("specifications")
        if isinstance(nested, dict):
            return nested
    return {}


def _candidate_relevance_proven(requirement_text: str, candidate: Any) -> bool:
    """Keep only review candidates with meaningful retrieval evidence.

    Search is allowed to return broad lexical candidates for discovery, but a
    costing line must not present a product when the only reason is a weak
    generic-token overlap. Real catalogue candidates with technical, exact,
    fuzzy or dimension evidence remain eligible for the existing unit, price
    and compatibility gates.
    """
    designation = str(_candidate_value(candidate, "designation") or "").strip()
    if not designation:
        # Hand-built/imported matcher results without a designation cannot be
        # scored here; preserve the downstream safety gates and test doubles.
        return True
    reasons = set(_candidate_value(candidate, "match_reasons") or [])
    score = float(_candidate_value(candidate, "score") or 0)
    return not (reasons == {"normalized token match"} and score < 15.0)


def _candidate_work_rate_breakdown(
    candidate: Any,
    *,
    quantity: Decimal,
    output_unit: str | None,
    target_currency: str | None,
) -> dict[str, Any]:
    """Resolve a persisted work-rate candidate into an auditable breakdown."""
    raw = _candidate_value(candidate, "raw")
    raw = raw if isinstance(raw, dict) else {}
    components = raw.get("work_rate_components") or raw.get("cost_components")
    if isinstance(components, str):
        try:
            components = json.loads(components)
        except (TypeError, ValueError, json.JSONDecodeError):
            components = None
    if isinstance(components, list) and components:
        return decompose_construction_work_rate(
            quantity,
            output_unit,
            components,
            target_currency=target_currency,
        )

    # A direct installed-work rate is valid only when its own source and HT
    # basis are explicit. It remains separate from a material catalogue price.
    source_file = str(raw.get("source_file") or "").strip()
    source_url = str(raw.get("source_url") or "").strip()
    price_basis = str(raw.get("price_type") or raw.get("price_basis") or "").strip().lower()
    currency = _clean_currency(_candidate_value(candidate, "currency"))
    price = _decimal(_candidate_value(candidate, "price"))
    if price is None or price <= 0:
        return {"status": "unresolved", "reason": "work_rate_price_missing"}
    if not currency:
        return {"status": "unresolved", "reason": "work_rate_currency_missing"}
    if target_currency and currency != target_currency.upper():
        return {"status": "unresolved", "reason": "work_rate_currency_incompatible"}
    if not (source_file or source_url):
        return {"status": "unresolved", "reason": "work_rate_provenance_missing"}
    if not price_basis:
        return {"status": "unresolved", "reason": "work_rate_price_basis_missing"}
    unit_rate = _money(price)
    total = _money(quantity * unit_rate)
    return {
        "status": "priced",
        "output_unit": normalize_unit(output_unit),
        "currency": currency,
        "unit_rate_ht": float(unit_rate),
        "line_total_ht": float(total),
        "components": [{
            "kind": "installed_work",
            "description": _candidate_value(candidate, "designation"),
            "input_unit": normalize_unit(_candidate_value(candidate, "unit")),
            "quantity_per_output": 1.0,
            "unit_price_ht": float(unit_rate),
            "currency": currency,
            "total_ht": float(total),
            "price_basis": price_basis,
            "source_file": source_file or None,
            "source_url": source_url or None,
            "source_page": raw.get("source_page"),
            "source_row": raw.get("source_row"),
            "productivity": raw.get("productivity"),
        }],
    }


def _unpriced_row(
    line: dict[str, Any],
    designation: str,
    warning: str,
    *,
    unit: str | None = None,
    candidate_alternatives: list[dict[str, Any]] | None = None,
    pricing_scope: str | None = None,
) -> dict[str, Any]:
    return {
        "line_item_id": line.get("line_item_id"),
        "designation": designation,
        "quantity": _number(line.get("quantity", line.get("quantite"))),
        "unit_code": unit or normalize_unit(line.get("unit_code", line.get("unit", line.get("unite")))),
        "unit_price_ht": None,
        "currency": None,
        "line_total_ht": None,
        "automation_status": "needs_review",
        "review_status": "pending",
        "reviewed_by": None,
        "reviewed_at": None,
        "review_note": None,
        "pricing_scope": pricing_scope,
        "pricing_kind": line.get("pricing_kind"),
        "product_id": None,
        "supplier_id": None,
        "source_file": line.get("source_file"),
        "source_page": line.get("page_no"),
        "source_row": line.get("row_no"),
        "source_span_id": line.get("source_span_id"),
        "source_sheet": line.get("source_sheet"),
        "source_cell_range": line.get("source_cell_range"),
        "source_evidence": line.get("source_evidence"),
        "price_valid_until": line.get("price_valid_until"),
        "candidate_alternatives": candidate_alternatives or [],
        "match_score": None,
        "match_reasons": [],
        "warnings": [warning],
        "cost_breakdown": None,
    }


def _approved_price_selection(
    line: dict[str, Any],
    designation: str,
    unit: str | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read a persisted human supplier-price decision without re-matching it.

    The line item stores a small immutable snapshot in ``price_provenance``.
    The snapshot is intentionally fingerprinted to the reviewed designation
    and unit: changing either value invalidates the selection instead of
    silently carrying a potentially incompatible price into a new estimate.
    """
    selected_product_id = str(line.get("selected_product_id") or "").strip()
    provenance = line.get("price_provenance")
    if not selected_product_id and not provenance:
        return None, None
    if isinstance(provenance, str):
        try:
            provenance = json.loads(provenance)
        except (TypeError, ValueError, json.JSONDecodeError):
            provenance = None
    if not isinstance(provenance, dict):
        return None, "approved_price_selection_missing_provenance"
    if str(provenance.get("product_id") or "").strip() != selected_product_id:
        return None, "approved_price_selection_inconsistent"
    approved_designation = str(provenance.get("line_designation") or "").strip()
    if not approved_designation or normalize_search_text(approved_designation) != normalize_search_text(designation):
        return None, "approved_price_selection_stale"
    approved_unit = normalize_unit(provenance.get("line_unit"))
    if approved_unit != unit:
        return None, "approved_price_selection_stale"
    if not str(provenance.get("reviewer_id") or "").strip():
        return None, "approved_price_selection_missing_reviewer"
    return provenance, None


def _approved_selection_candidate(selection: dict[str, Any]) -> dict[str, Any]:
    """Adapt the persisted approval snapshot to the normal candidate contract."""
    return {
        "product_id": selection.get("product_id"),
        "supplier_id": selection.get("supplier_id"),
        "reference": selection.get("reference"),
        "designation": selection.get("product_designation") or selection.get("line_designation"),
        "unit": selection.get("unit"),
        "price": selection.get("price"),
        "currency": selection.get("currency"),
        "score": selection.get("score") or 100.0,
        "match_reasons": selection.get("match_reasons") or ["persisted human approval"],
        "source_type": "supplier_product",
        "raw": {
            "source_file": selection.get("source_file"),
            "source_url": selection.get("source_url"),
            "price_type": selection.get("price_basis"),
            "specifications": selection.get("specifications") or {},
        },
    }


def _candidate_alternative(candidate: Any, rejection_reason: str) -> dict[str, Any]:
    """Return a small, safe audit record for a rejected catalogue candidate."""
    return {
        "product_id": _candidate_value(candidate, "product_id"),
        "supplier_id": _candidate_value(candidate, "supplier_id"),
        "reference": _candidate_value(candidate, "reference"),
        "designation": _candidate_value(candidate, "designation"),
        "supplier_name": _candidate_value(candidate, "supplier_name"),
        "unit": _candidate_value(candidate, "unit"),
        "price": _candidate_value(candidate, "price"),
        "currency": _candidate_value(candidate, "currency"),
        "score": _candidate_value(candidate, "score"),
        "price_basis": _candidate_price_basis(candidate),
        "source_url": _candidate_source_url(candidate),
        "source_file": _candidate_raw_value(candidate, "source_file"),
        "specifications": _candidate_specifications(candidate),
        "rejection_reason": rejection_reason,
        "match_reasons": list(_candidate_value(candidate, "match_reasons") or []),
    }


def _candidate_value(candidate: Any, key: str) -> Any:
    if isinstance(candidate, dict):
        return candidate.get(key)
    return getattr(candidate, key, None)


def _candidate_raw_value(candidate: Any, key: str) -> Any:
    raw = _candidate_value(candidate, "raw")
    if isinstance(raw, dict):
        return raw.get(key)
    return None


def _candidate_source_url(candidate: Any) -> str | None:
    """Extract a source URL without treating arbitrary catalogue text as a link."""
    raw = _candidate_value(candidate, "raw")
    if not isinstance(raw, dict):
        return None
    direct = raw.get("source_url")
    if isinstance(direct, str) and direct.startswith(("http://", "https://")):
        return direct
    details = raw.get("details")
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except (TypeError, ValueError):
            details = None
    if isinstance(details, dict):
        source_url = details.get("source_url")
        if isinstance(source_url, str) and source_url.startswith(("http://", "https://")):
            return source_url
    return None


def _candidate_validity_date(candidate: Any) -> str | None:
    """Return a source validity date in ISO form when one is present."""
    direct = _candidate_value(candidate, "validity_date")
    raw = _candidate_value(candidate, "raw")
    if direct in (None, "") and isinstance(raw, dict):
        direct = raw.get("validity_date")
    if direct in (None, ""):
        return None
    value = str(direct).strip()[:10]
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _candidate_pricing_scope(candidate: Any) -> str:
    """Resolve the evidence scope carried by a matched price source."""
    raw = _candidate_value(candidate, "raw")
    direct = _candidate_value(candidate, "pricing_scope")
    if direct in (None, "") and isinstance(raw, dict):
        direct = raw.get("pricing_scope")
    if direct not in (None, ""):
        return str(direct).strip().lower()
    source_type = str(_candidate_value(candidate, "source_type") or "supplier_product").strip().lower()
    return "historical_quote_ratebook" if source_type == "historical_quote" else "supplier_catalogue"


def _candidate_pricing_kind(candidate: Any) -> str | None:
    raw = _candidate_value(candidate, "raw")
    direct = _candidate_value(candidate, "pricing_kind")
    if direct in (None, "") and isinstance(raw, dict):
        direct = raw.get("pricing_kind")
    return str(direct).strip().lower() if direct not in (None, "") else None


def _candidate_price_basis(candidate: Any) -> str | None:
    """Return an explicit catalogue price basis when the source provides one.

    A missing basis is retained for backward-compatible fixtures and legacy
    rows. An explicit non-HT/unknown basis is not silently treated as an HT
    price; the estimator leaves that candidate for review.
    """
    raw = _candidate_value(candidate, "raw")
    if not isinstance(raw, dict):
        return None
    direct = raw.get("price_type") or raw.get("price_basis")
    if direct:
        return str(direct).strip().lower()
    details = raw.get("details")
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except (TypeError, ValueError, json.JSONDecodeError):
            details = None
    if isinstance(details, dict):
        value = details.get("price_type") or details.get("price_basis")
        if value:
            return str(value).strip().lower()
    return None


def _technical_compatibility_proven(requirement_text: str, candidate: Any) -> bool:
    """Reject priced matches that omit explicit high-risk technical tokens.

    This is intentionally conservative. Missing evidence is a review exception,
    not proof that two products are equivalent.
    """
    requirement_norm = normalize_search_text(requirement_text)
    if not requirement_norm:
        return True
    raw = _candidate_value(candidate, "raw")
    candidate_parts = [
        _candidate_value(candidate, "designation"),
        _candidate_value(candidate, "reference"),
        _candidate_value(candidate, "brand"),
        _candidate_value(candidate, "category"),
    ]
    if isinstance(raw, dict):
        candidate_parts.extend(
            raw.get(key)
            for key in ("designation", "reference", "marque", "brand", "categorie", "category", "specifications")
        )
    candidate_norm = normalize_search_text(" ".join(str(part or "") for part in candidate_parts))
    requirement_tokens = set(requirement_norm.split())
    candidate_tokens = set(candidate_norm.split())
    requirement_compact = requirement_norm.replace(" ", "")
    candidate_compact = candidate_norm.replace(" ", "")

    for standard in ("cat6a", "cat7", "ip20", "ip55", "ip65", "ip44", "5g6", "5g2.5", "5g1.5"):
        if standard in requirement_compact and standard not in candidate_compact:
            return False

    shielding_groups = (("f", "ftp"), ("s", "ftp"), ("utp",))
    for group in shielding_groups:
        if set(group).issubset(requirement_tokens) and not set(group).issubset(candidate_tokens):
            return False

    if ("ohm" in requirement_tokens or "ohms" in requirement_tokens) and "100" in requirement_tokens and "100" not in candidate_tokens:
        return False

    # Thickness is a critical construction specification. A generic
    # waterproofing/insulation product must not be priced for a requirement
    # that explicitly asks for a different millimetre thickness.
    required_thickness = _millimetre_values(requirement_norm)
    if required_thickness and not required_thickness.issubset(_millimetre_values(candidate_norm)):
        return False

    # A BOQ row that explicitly leaves the diameter open (for example
    # ``tube PPR de tout diamètre``) cannot be priced from one specific-size
    # catalogue row. Conversely, when the requirement names a diameter, the
    # candidate must carry the same diameter evidence.
    requirement_diameters = _diameter_values(requirement_norm)
    candidate_diameters = _diameter_values(candidate_norm)
    if any(marker in requirement_norm for marker in ("tout diametre", "tout dn", "all diameters")):
        if candidate_diameters:
            return False
    elif requirement_diameters and not requirement_diameters.issubset(candidate_diameters):
        return False
    return True


def _millimetre_values(text: str) -> set[str]:
    values: set[str] = set()
    for match in re.finditer(r"\b(\d+(?:[.,]\d+)?)\s*mm\b", text, flags=re.IGNORECASE):
        try:
            normalized = format(Decimal(match.group(1).replace(",", ".")), "f").rstrip("0").rstrip(".")
        except (InvalidOperation, ValueError):
            continue
        values.add(normalized)
    return values


def _diameter_values(text: str) -> set[str]:
    """Extract explicit pipe/product diameters from common BOQ notation."""
    normalized = normalize_search_text(text)
    values: set[str] = set()
    patterns = (
        r"(?:diametre|diameter|dn)\s*=?\s*(\d+(?:[.,]\d+)?)",
        r"\b(\d+(?:[.,]\d+)?)\s*ø\b",
        r"\b(\d+(?:[.,]\d+)?)\s*dn\b",
        r"ø\s*(\d+(?:[.,]\d+)?)",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, normalized, flags=re.IGNORECASE):
            try:
                value = format(Decimal(match.group(1).replace(",", ".")), "f").rstrip("0").rstrip(".")
            except (InvalidOperation, ValueError):
                continue
            values.add(value)
    return values


def _decimal(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _number(value: Any) -> float | None:
    decimal_value = _decimal(value)
    return float(decimal_value) if decimal_value is not None else None


def _clean_currency(value: Any) -> str | None:
    value = str(value or "").strip().upper()
    return value or None
