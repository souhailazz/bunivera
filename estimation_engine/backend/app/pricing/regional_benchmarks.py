"""Import and query Morocco's public regional construction benchmarks.

The dataset is a regional DH/m² indicator by building type, standing and
trade.  It is useful for context and sanity checks, but it is intentionally
not a line-level price source and is never returned by the supplier matcher.
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal, InvalidOperation
from datetime import datetime
from typing import Any, Iterable

from psycopg.types.json import Json

from ..db import get_connection


DATASET_NAME = "Morocco regional construction cost"
SOURCE_URL = (
    "https://data.gov.ma/data/dataset/"
    "e71ae986-ef49-4cba-b003-fde852c1476f/resource/"
    "4ef83a69-6c86-4a37-9f87-47c607b7fac8/download/cout_construction_regions.csv"
)
LICENSE_NAME = "ODbL"
ATTRIBUTION = "Moroccan Ministry of National Territory Planning, Urbanism, Housing and City Policy (MATNUHPV)"


def parse_csv_rows(content: str | bytes) -> list[dict[str, Any]]:
    """Parse the official semicolon-delimited UTF-8 CSV defensively."""
    if isinstance(content, bytes):
        text = content.decode("utf-8-sig")
    else:
        text = content.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    required = {"Région", "Type", "Standing", "Corps de métier", "Année", "Coût de construction (en DH)"}
    if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
        raise ValueError("Regional benchmark CSV has an unexpected schema")

    rows: list[dict[str, Any]] = []
    for raw in reader:
        region = str(raw.get("Région") or "").strip()
        building_type = str(raw.get("Type") or "").strip()
        standing = str(raw.get("Standing") or "").strip()
        trade = str(raw.get("Corps de métier") or "").strip()
        if not all((region, building_type, standing, trade)):
            continue
        raw_cost = str(raw.get("Coût de construction (en DH)") or "").strip()
        if not raw_cost or raw_cost.lower() in {"non disponible", "non disponiblee", "n/a", "na"}:
            # Preserve the source semantics without turning a missing public
            # observation into a zero-cost benchmark.
            continue
        try:
            year = int(str(raw.get("Année") or "").strip())
            cost = Decimal(raw_cost.replace(",", "."))
        except (TypeError, ValueError, InvalidOperation) as exc:
            raise ValueError(f"Invalid regional benchmark row: {raw}") from exc
        if year < 2000 or cost < 0:
            raise ValueError(f"Invalid regional benchmark values: {raw}")
        rows.append(
            {
                "source_dataset": DATASET_NAME,
                "source_url": SOURCE_URL,
                "license_name": LICENSE_NAME,
                "attribution": ATTRIBUTION,
                "region": region,
                "building_type": building_type,
                "standing": standing,
                "trade": trade,
                "year": year,
                "cost_dh": cost,
                "unit_basis": "DH/m²",
                "raw_row": dict(raw),
            }
        )
    return rows


def import_rows(rows: Iterable[dict[str, Any]]) -> int:
    """Upsert verified source rows and return the number of rows processed."""
    normalized = list(rows)
    if not normalized:
        return 0
    with get_connection() as conn:
        conn.executemany(
            """
            INSERT INTO regional_benchmarks
                (source_dataset, source_url, license_name, attribution,
                 region, building_type, standing, trade, year, cost_dh,
                 unit_basis, raw_row)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source_url, region, building_type, standing, trade, year)
            DO UPDATE SET
                source_dataset = EXCLUDED.source_dataset,
                license_name = EXCLUDED.license_name,
                attribution = EXCLUDED.attribution,
                cost_dh = EXCLUDED.cost_dh,
                unit_basis = EXCLUDED.unit_basis,
                raw_row = EXCLUDED.raw_row,
                imported_at = NOW()
            """,
            [
                (
                    row["source_dataset"], row["source_url"], row["license_name"],
                    row["attribution"], row["region"], row["building_type"],
                    row["standing"], row["trade"], row["year"], row["cost_dh"],
                    row["unit_basis"], Json(row["raw_row"]),
                )
                for row in normalized
            ],
        )
    return len(normalized)


def list_benchmarks(
    *,
    region: str | None = None,
    building_type: str | None = None,
    standing: str | None = None,
    trade: str | None = None,
    year: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    for column, value in (
        ("region", region),
        ("building_type", building_type),
        ("standing", standing),
        ("trade", trade),
        ("year", year),
    ):
        if value not in (None, ""):
            clauses.append(f"{column} = ?")
            params.append(value)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT benchmark_id, source_dataset, source_url, license_name,
                   attribution, region, building_type, standing, trade, year,
                   cost_dh, unit_basis, imported_at
            FROM regional_benchmarks
            {where}
            ORDER BY year DESC, region, building_type, standing, trade
            LIMIT ?
            """,
            [*params, max(1, min(int(limit), 1000))],
        ).fetchall()
    return [
        {
            key: (
                float(value) if isinstance(value, Decimal)
                else value.isoformat() if isinstance(value, datetime)
                else value
            )
            for key, value in ((key, row[key]) for key in row.keys())
        }
        for row in rows
    ]


def count_benchmarks() -> int:
    with get_connection() as conn:
        row = conn.execute("SELECT COUNT(*) AS count FROM regional_benchmarks").fetchone()
    return int(row["count"] or 0) if row else 0
