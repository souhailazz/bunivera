from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

import pandas as pd

ROOT_DIR = Path(__file__).resolve().parents[2]
EXCEL_MODULE_ROOT = ROOT_DIR / "excel extract"
if str(EXCEL_MODULE_ROOT) not in sys.path:
    sys.path.insert(0, str(EXCEL_MODULE_ROOT))

from bordereau_extractor.exporter import export_csv, export_debug_workbook, export_json
from bordereau_extractor.extractor import extract_workbook
from bordereau_extractor.reader import read_workbook


PDF_EXTENSIONS = {".pdf", ".docx"}
EXCEL_EXTENSIONS = {".xls", ".xlsx", ".xlsm"}
ZIP_EXTENSIONS = {".zip"}
IDENTITE_FIELD_SPECS = (
    ("fiche_projet", "Fiche Projet"),
    ("maitre_ouvrage", "Maitre d'Ouvrage"),
    ("objet_consultation", "Objet de la consultation"),
    ("localisation", "Localisation"),
    ("description_consistance", "Description / consistance"),
    ("lot", "Lot"),
    ("reference_dce", "Reference DCE"),
    ("bureau_etudes_techniques", "Bureau d'Etudes Techniques"),
    ("intervenants_principaux", "Intervenants principaux"),
    ("shob_surfaces", "SHOB / surfaces"),
    ("duree_travaux", "Duree des travaux"),
    ("calendrier", "Calendrier / delais"),
    ("validite_offres", "Validite des offres"),
    ("nature_forme_marche", "Nature / forme du marche"),
    ("garanties_cautions_paiement", "Garanties / cautions / paiement"),
)
PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "GIT_HTTP_PROXY",
    "GIT_HTTPS_PROXY",
)


@dataclass(slots=True)
class DetectedBundle:
    input_dir: Path
    all_files: list[Path]
    pdf_files: list[Path]
    excel_files: list[Path]
    rc_candidates: list[Path]
    descriptif_candidates: list[Path]
    bordereau_candidates: list[Path]


@dataclass(slots=True)
class SynthesisOutputs:
    output_dir: Path
    identite_path: Path
    synthese_path: Path
    stdout: str
    stderr: str


@dataclass(slots=True)
class BordereauOutputs:
    output_dir: Path
    json_path: Path
    csv_path: Path
    debug_xlsx_path: Path
    produits_csv_path: Path
    produits_txt_path: Path
    items_df: pd.DataFrame
    products_df: pd.DataFrame


def slugify(value: str) -> str:
    compact = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    return compact or "run"


def normalize_name(value: str) -> str:
    text = value.lower()
    replacements = {
        "é": "e",
        "è": "e",
        "ê": "e",
        "ë": "e",
        "à": "a",
        "â": "a",
        "ä": "a",
        "î": "i",
        "ï": "i",
        "ô": "o",
        "ö": "o",
        "ù": "u",
        "û": "u",
        "ü": "u",
        "ç": "c",
        "œ": "oe",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def create_run_dir(workspace_root: Path, prefix: str) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = workspace_root / prefix / timestamp
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_extract_zip(zip_path: Path, destination: Path) -> None:
    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.infolist():
            member_path = destination / member.filename
            resolved = member_path.resolve()
            if destination.resolve() not in resolved.parents and resolved != destination.resolve():
                continue
            if member.is_dir():
                resolved.mkdir(parents=True, exist_ok=True)
            else:
                resolved.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, resolved.open("wb") as target:
                    shutil.copyfileobj(source, target)


def save_uploaded_files(uploaded_files: Iterable[object], workspace_root: Path) -> Path:
    input_dir = create_run_dir(workspace_root, "uploads")
    for uploaded in uploaded_files:
        filename = Path(uploaded.name).name
        target = input_dir / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(uploaded.getbuffer())
        if target.suffix.lower() in ZIP_EXTENSIONS:
            extract_dir = input_dir / slugify(target.stem)
            extract_dir.mkdir(parents=True, exist_ok=True)
            _safe_extract_zip(target, extract_dir)
    return input_dir


def detect_bundle(input_dir: Path) -> DetectedBundle:
    all_files = sorted([path for path in input_dir.rglob("*") if path.is_file()])
    pdf_files = [path for path in all_files if path.suffix.lower() in PDF_EXTENSIONS]
    excel_files = [path for path in all_files if path.suffix.lower() in EXCEL_EXTENSIONS]

    rc_candidates: list[Path] = []
    descriptif_candidates: list[Path] = []
    bordereau_candidates: list[Path] = []

    for path in pdf_files:
        name = normalize_name(path.name)
        if any(keyword in name for keyword in (" rc ", "reglement consultation", "reglement de consultation", "consultation restreinte")) or name.startswith("rc "):
            rc_candidates.append(path)
        elif any(keyword in name for keyword in ("descriptif", "cctp", "pieces ecrites", "piece ecrite", "devis descriptif")):
            descriptif_candidates.append(path)
        elif "fluide" in name or "fluides" in name or "lot" in name or "dce" in name:
            descriptif_candidates.append(path)

    for path in excel_files:
        name = normalize_name(path.name)
        if any(keyword in name for keyword in ("bordereau", "bpu", "dpgf", "boq", "prix", "devis quantitatif")):
            bordereau_candidates.append(path)

    if not descriptif_candidates:
        descriptif_candidates = [path for path in pdf_files if path not in rc_candidates]
    if not bordereau_candidates:
        bordereau_candidates = excel_files[:]

    return DetectedBundle(
        input_dir=input_dir,
        all_files=all_files,
        pdf_files=pdf_files,
        excel_files=excel_files,
        rc_candidates=rc_candidates,
        descriptif_candidates=descriptif_candidates,
        bordereau_candidates=bordereau_candidates,
    )


def list_workbook_sheet_names(excel_path: Path) -> list[str]:
    return [sheet.name for sheet in read_workbook(excel_path)]


def default_sheet_selection(sheet_names: list[str]) -> list[str]:
    selected = [name for name in sheet_names if "recap" not in normalize_name(name)]
    return selected or sheet_names[:]


def _copy_selected_files(paths: list[Path], target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    for path in paths:
        destination = target_dir / path.name
        shutil.copy2(path, destination)
    return target_dir


def _find_single_output_file(output_root: Path, filename: str) -> Path:
    candidates = sorted(output_root.rglob(filename), key=lambda item: item.stat().st_mtime, reverse=True)
    if not candidates:
        raise FileNotFoundError(f"Sortie introuvable: {filename}")
    return candidates[0]


def _extract_pdf_text_for_prompt(pdf_path: Path, max_chars: int = 18000) -> str:
    try:
        from pypdf import PdfReader
    except Exception:
        return ""

    try:
        reader = PdfReader(str(pdf_path), strict=False)
    except Exception:
        return ""

    blocks: list[str] = []
    consumed = 0
    for page_number, page in enumerate(reader.pages, start=1):
        try:
            text = (page.extract_text() or "").strip()
        except Exception:
            text = ""
        if not text:
            continue
        block = f"[Page {page_number}]\n{text}\n"
        consumed += len(block)
        blocks.append(block)
        if consumed >= max_chars:
            break

    joined = "\n".join(blocks).strip()
    if len(joined) > max_chars:
        joined = joined[:max_chars]
    return joined


def _extract_json_from_llm_response(raw_text: str) -> dict[str, object]:
    text = (raw_text or "").strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]

    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise RuntimeError("Reponse Gemini invalide: objet JSON attendu.")
    return parsed


def _clean_field_value(value: object) -> str:
    if value is None:
        return "Non trouve"
    text = str(value).strip()
    if not text:
        return "Non trouve"
    return re.sub(r"\s+", " ", text)


def _coerce_identite_fields(raw_fields: object) -> dict[str, str]:
    source = raw_fields if isinstance(raw_fields, dict) else {}
    fields: dict[str, str] = {}
    for key, _label in IDENTITE_FIELD_SPECS:
        fields[key] = _clean_field_value(source.get(key) if isinstance(source, dict) else None)
    return fields


def _build_identite_markdown(fields: dict[str, str]) -> str:
    lines = ["# Identite du Projet", ""]
    for key, label in IDENTITE_FIELD_SPECS:
        lines.append(f"**{label}:** {fields.get(key, 'Non trouve')}")
        lines.append("")
    return "\n".join(lines).strip()


def _call_gemini_text(api_key: str, prompt: str, model_name: str | None = None) -> str:
    if not api_key:
        raise RuntimeError("Cle Gemini manquante.")

    selected_model = (model_name or os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash-lite").strip()
    if not selected_model.startswith("models/"):
        selected_model = f"models/{selected_model}"

    url = f"https://generativelanguage.googleapis.com/v1beta/{selected_model}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 8192,
        },
    }

    request = urllib.request.Request(
        url=f"{url}?key={api_key}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
        raise RuntimeError(f"Erreur Gemini HTTP {exc.code}: {body}") from exc
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc

    parsed = json.loads(raw)
    candidates = parsed.get("candidates") or []
    if not candidates:
        raise RuntimeError("Aucune reponse renvoyee par Gemini.")
    content = (candidates[0] or {}).get("content") or {}
    parts = content.get("parts") or []
    chunks = [part.get("text", "") for part in parts if isinstance(part, dict)]
    text = "\n".join(chunks).strip()
    if not text:
        raise RuntimeError("Reponse Gemini vide.")
    return text


def _run_python_gemini_synthesis(pdf_paths: list[Path], output_dir: Path, api_key: str) -> tuple[Path, Path, str]:
    max_total_chars = 70000
    consumed = 0
    sections: list[str] = []

    for pdf_path in pdf_paths:
        text = _extract_pdf_text_for_prompt(pdf_path, max_chars=18000)
        if not text:
            continue
        remaining = max_total_chars - consumed
        if remaining <= 0:
            break
        excerpt = text[:remaining]
        consumed += len(excerpt)
        sections.append(f"### Document: {pdf_path.name}\n{excerpt}")

    if not sections:
        sections.append("Aucun texte exploitable n'a pu etre extrait des PDF.")

    prompt = (
        "Tu es expert en dossiers de consultation construction.\n"
        "A partir des extraits ci-dessous, genere une sortie JSON stricte avec exactement ces champs:\n"
        "{\n"
        '  "identite_fields": {\n'
        '    "fiche_projet": "...",\n'
        '    "maitre_ouvrage": "...",\n'
        '    "objet_consultation": "...",\n'
        '    "localisation": "...",\n'
        '    "description_consistance": "...",\n'
        '    "lot": "...",\n'
        '    "reference_dce": "...",\n'
        '    "bureau_etudes_techniques": "...",\n'
        '    "intervenants_principaux": "...",\n'
        '    "shob_surfaces": "...",\n'
        '    "duree_travaux": "...",\n'
        '    "calendrier": "...",\n'
        '    "validite_offres": "...",\n'
        '    "nature_forme_marche": "...",\n'
        '    "garanties_cautions_paiement": "..."\n'
        "  },\n"
        '  "synthese_markdown": "..."\n'
        "}\n\n"
        "Contraintes:\n"
        "- Langue: francais\n"
        "- Pas d'invention: ecris 'Non trouve' quand l'info est absente\n"
        "- Tous les champs de identite_fields sont obligatoires\n"
        "- synthese_markdown doit etre une synthese detaillee structuree\n"
        "- La fiche projet doit couvrir au minimum: objet, localisation, consistance, SHOB/surfaces, intervenants, duree, validite des offres, nature/forme du marche, garanties/cautions/paiement\n"
        "- La synthese detaillee doit etre structuree avec des sections explicites, courtes et professionnelles\n"
        "- Retourne uniquement du JSON valide, sans texte additionnel\n\n"
        "Extraits documents:\n\n"
        + "\n\n".join(sections)
    )

    raw = _call_gemini_text(api_key=api_key, prompt=prompt)
    parsed = _extract_json_from_llm_response(raw)

    identite_fields = _coerce_identite_fields(parsed.get("identite_fields"))
    identite_markdown = _build_identite_markdown(identite_fields)
    synthese_markdown = str(parsed.get("synthese_markdown") or "").strip()

    if not identite_markdown:
        identite_markdown = "# Identite du Projet\n\nNon trouve.\n"
    if not synthese_markdown:
        synthese_markdown = "# Synthese detaillee\n\nNon trouve.\n"

    identite_path = output_dir / "identite-projet.md"
    synthese_path = output_dir / "synthese-detaillee.md"
    identite_path.write_text(identite_markdown + "\n", encoding="utf-8")
    synthese_path.write_text(synthese_markdown + "\n", encoding="utf-8")

    return identite_path, synthese_path, "Python Gemini fallback"


def _run_python_local_synthesis(pdf_paths: list[Path], output_dir: Path) -> tuple[Path, Path, str]:
    extracted: list[str] = []
    for path in pdf_paths:
        text = _extract_pdf_text_for_prompt(path, max_chars=8000)
        if text:
            extracted.append(f"## {path.name}\n{text}")

    combined = "\n\n".join(extracted)
    lines = [line.strip() for line in combined.splitlines() if line.strip()]

    def _guess(patterns: list[str]) -> str:
        for pattern in patterns:
            match = re.search(pattern, combined, flags=re.IGNORECASE)
            if match:
                return re.sub(r"\s+", " ", match.group(1)).strip(" .:-")
        return "Non trouve"

    fiche_projet = _guess([r"(?:fiche projet|intitule du projet|nom du projet)\s*[:\-]\s*(.{5,140})"])
    maitre_ouvrage = _guess([r"(?:ma[iî]tre d[’']ouvrage|maitrise d[’']ouvrage)\s*[:\-]\s*(.{3,140})"])
    objet = _guess([r"(?:objet(?: de la consultation)?|projet)\s*[:\-]\s*(.{5,140})"])
    localisation = _guess([r"(?:localisation|adresse|situe|situee|situe)\s*[:\-]\s*(.{5,120})"])
    consistance = _guess([r"(?:consistance|description du projet|description)\s*[:\-]\s*(.{5,220})"])
    lot = _guess([r"(?:lot|lot n[°o]?)\s*[:\-]\s*(.{2,120})"])
    reference_dce = _guess([r"(?:reference dce|ref(?:erence)? dce|dce)\s*[:\-]\s*(.{3,140})"])
    bureau_etudes = _guess([r"(?:bureau d[’']etudes techniques|bet|bureau d[’']etudes)\s*[:\-]\s*(.{3,140})"])
    intervenants = _guess([r"(?:intervenants principaux|intervenants)\s*[:\-]\s*(.{3,220})"])
    shob_surfaces = _guess([r"(?:shob|surface(?:s)?|superficie(?:s)?)\s*[:\-]\s*(.{2,140})"])
    duree = _guess([r"(?:duree|dur[eé]e)\s*(?:des travaux)?\s*[:\-]\s*(.{2,100})"])
    calendrier = _guess([r"(?:calendrier|planning|delai(?:s)?)\s*[:\-]\s*(.{2,140})"])
    validite = _guess([r"(?:validite|validit[eé])\s*(?:des offres)?\s*[:\-]\s*(.{2,100})"])
    nature_marche = _guess([r"(?:nature|forme du marche|type de marche)\s*[:\-]\s*(.{2,140})"])
    garanties = _guess([r"(?:garanties?|cautions?|paiement)\s*[:\-]\s*(.{2,180})"])

    key_points = [line for line in lines if len(line) >= 45][:20]
    if not key_points:
        key_points = ["Non trouve"]

    identite_fields = {
        "fiche_projet": fiche_projet if fiche_projet != "Non trouve" else objet,
        "maitre_ouvrage": maitre_ouvrage,
        "objet_consultation": objet,
        "localisation": localisation,
        "description_consistance": consistance,
        "lot": lot,
        "reference_dce": reference_dce,
        "bureau_etudes_techniques": bureau_etudes,
        "intervenants_principaux": intervenants,
        "shob_surfaces": shob_surfaces,
        "duree_travaux": duree,
        "calendrier": calendrier,
        "validite_offres": validite,
        "nature_forme_marche": nature_marche,
        "garanties_cautions_paiement": garanties,
    }
    identite_markdown = _build_identite_markdown(identite_fields)

    synthese_markdown = (
        "# Synthese detaillee\n\n"
        "## Points cles detectes\n"
        + "\n".join(f"- {point}" for point in key_points)
        + "\n\n## Vigilance\n- Synthese locale heuristique (mode fallback), verifier les informations contractuelles.\n"
    )

    identite_path = output_dir / "identite-projet.md"
    synthese_path = output_dir / "synthese-detaillee.md"
    identite_path.write_text(identite_markdown + "\n", encoding="utf-8")
    synthese_path.write_text(synthese_markdown + "\n", encoding="utf-8")

    return identite_path, synthese_path, "Python local fallback"


def run_dossier_synthesis(
    pdf_paths: list[Path],
    workspace_root: Path,
    provider: str,
    api_key: str | None,
) -> SynthesisOutputs:
    if not pdf_paths:
        raise ValueError("Aucun PDF selectionne pour la synthese.")
    if provider == "gemini" and not api_key:
        raise ValueError("Une cle Gemini est requise pour le mode Gemini.")

    run_dir = create_run_dir(workspace_root, "synthese")
    input_dir = _copy_selected_files(pdf_paths, run_dir / "input")
    output_dir = run_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)

    agent_exe = ROOT_DIR / "BuniveraDossierProcessor.exe"
    can_run_native_agent = os.name == "nt" and agent_exe.exists()

    if not can_run_native_agent:
        stderr_parts: list[str] = []
        if provider == "gemini":
            try:
                identite_path, synthese_path, stdout_text = _run_python_gemini_synthesis(
                    pdf_paths=pdf_paths,
                    output_dir=output_dir,
                    api_key=api_key or "",
                )
                return SynthesisOutputs(
                    output_dir=output_dir,
                    identite_path=identite_path,
                    synthese_path=synthese_path,
                    stdout=stdout_text,
                    stderr="",
                )
            except Exception as exc:
                stderr_parts.append(f"Gemini fallback indisponible: {exc}")

        identite_path, synthese_path, stdout_text = _run_python_local_synthesis(
            pdf_paths=pdf_paths,
            output_dir=output_dir,
        )
        return SynthesisOutputs(
            output_dir=output_dir,
            identite_path=identite_path,
            synthese_path=synthese_path,
            stdout=stdout_text,
            stderr="\n".join(stderr_parts),
        )

    command = [
        str(agent_exe),
        "--input",
        str(input_dir),
        "--output",
        str(output_dir),
        "--provider",
        provider,
    ]
    if api_key:
        command.extend(["--api-key", api_key])

    env = os.environ.copy()
    for key in PROXY_ENV_KEYS:
        env.pop(key, None)
    if api_key:
        env["GEMINI_API_KEY"] = api_key

    completed = subprocess.run(
        command,
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    if completed.returncode != 0:
        message = completed.stderr.strip() or completed.stdout.strip() or "Echec du moteur dossier."
        raise RuntimeError(message)

    identite_path = _find_single_output_file(output_dir, "identite-projet.md")
    synthese_path = _find_single_output_file(output_dir, "synthese-detaillee.md")
    return SynthesisOutputs(
        output_dir=identite_path.parent,
        identite_path=identite_path,
        synthese_path=synthese_path,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def is_gemini_quota_error(message: str) -> bool:
    text = (message or "").lower()
    return any(
        marker in text
        for marker in (
            "quota exceeded",
            "resource_exhausted",
            "generate_content_free_tier_requests",
            "\"code\": 429",
            "please retry in",
        )
    )


def is_gemini_unavailable_error(message: str) -> bool:
    text = (message or "").lower()
    return any(
        marker in text
        for marker in (
            "\"code\": 503",
            "\"status\": \"unavailable\"",
            "currently experiencing high demand",
            "spikes in demand are usually temporary",
            "service unavailable",
        )
    )


def _clean_product_name(value: str) -> str:
    generic_norms = {
        "lunite",
        "unite",
        "lensemble",
        "ensemble",
        "lunite densemble",
        "unite densemble",
        "le metre lineaire",
        "metre lineaire",
        "le metre carre",
        "metre carre",
        "forfait",
    }
    parts = re.split(r"\r?\n|\|", value or "")
    cleaned: list[str] = []
    for part in parts:
        text = part.strip()
        if not text:
            continue
        norm = normalize_name(text).replace(" ", "")
        if norm in generic_norms:
            continue
        if cleaned and text == cleaned[-1]:
            continue
        cleaned.append(text)
    return " | ".join(cleaned).strip()


def _products_dataframe_from_items(items_df: pd.DataFrame) -> pd.DataFrame:
    filtered = items_df.loc[items_df["line_type"] == "item"].copy()
    if filtered.empty:
        return filtered

    filtered["product_name"] = filtered["designation"].fillna("").map(_clean_product_name)
    filtered = filtered.loc[filtered["product_name"].str.strip() != ""].copy()
    filtered = filtered.loc[~filtered["product_name"].isin(["Désignation des ouvrages", "Designation des ouvrages"])]
    filtered = filtered.loc[~filtered["code_article"].fillna("").str.match(r"^N\s*Prix$", case=False)]
    financial_re = r"^(?:t\.?\s*v\.?\s*a\.?.*|tva\b.*|total\b.*|sous\s*total\b.*|montant\b.*|net\s+a\s+payer\b.*|a\s+payer\b.*)$"
    filtered = filtered.loc[~filtered["product_name"].fillna("").str.match(financial_re, case=False)]
    filtered = filtered.loc[~filtered["code_article"].fillna("").str.match(financial_re, case=False)]

    return filtered[
        [
            "sheet_name",
            "row_index",
            "chapter",
            "subchapter",
            "code_article",
            "product_name",
            "unite",
            "quantite",
            "prix_unitaire",
            "montant",
            "confidence",
        ]
    ].reset_index(drop=True)


def extract_bordereau_outputs(
    excel_path: Path,
    workspace_root: Path,
    selected_sheets: list[str] | None = None,
) -> BordereauOutputs:
    run_dir = create_run_dir(workspace_root, "bordereau")
    result = extract_workbook(
        input_path=excel_path,
        forced_sheets=selected_sheets or None,
        all_sheets=False,
        debug=True,
    )

    json_path = export_json(result, run_dir)
    csv_path = export_csv(result, run_dir)
    debug_xlsx_path = export_debug_workbook(result, run_dir)

    items_df = pd.DataFrame([item.to_dict() for item in result.items])
    if items_df.empty:
        items_df = pd.DataFrame(
            columns=[
                "sheet_name",
                "row_index",
                "line_type",
                "lot",
                "chapter",
                "subchapter",
                "code_article",
                "designation",
                "unite",
                "quantite",
                "prix_unitaire",
                "montant",
                "raw_row",
                "confidence",
            ]
        )
    products_df = _products_dataframe_from_items(items_df)

    produits_csv_path = run_dir / "produits_extraits.csv"
    products_df.to_csv(produits_csv_path, index=False, encoding="utf-8-sig")

    produits_txt_path = run_dir / "noms_produits.txt"
    products_df["product_name"].dropna().to_csv(
        produits_txt_path,
        index=False,
        header=False,
        encoding="utf-8-sig",
    )

    return BordereauOutputs(
        output_dir=run_dir,
        json_path=json_path,
        csv_path=csv_path,
        debug_xlsx_path=debug_xlsx_path,
        produits_csv_path=produits_csv_path,
        produits_txt_path=produits_txt_path,
        items_df=items_df,
        products_df=products_df,
    )


def read_markdown(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def as_download_bytes(path: Path) -> bytes:
    return path.read_bytes()
