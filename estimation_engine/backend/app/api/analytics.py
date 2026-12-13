
from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from .. import repo_unified
from ..db_unified import get_connection

router = APIRouter()

@router.get("/insights")
async def get_insights():
    """Return only insights supported by stored supplier-price observations."""
    # Inflation is intentionally empty: the schema has no dated observation
    # series from which a defensible trend could be calculated.
    deals: list[dict] = []
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT
                fp.designation AS item,
                f.nom AS supplier,
                fp.prix_net_ht AS price,
                fp.devise AS currency,
                COUNT(*) OVER (PARTITION BY LOWER(TRIM(fp.designation))) AS price_count,
                AVG(fp.prix_net_ht) OVER (PARTITION BY LOWER(TRIM(fp.designation))) AS avg_price
            FROM fournisseur_produits fp
            JOIN fournisseurs f ON f.id = fp.fournisseur_id
            WHERE fp.prix_net_ht IS NOT NULL
              AND fp.prix_net_ht > 0
              AND TRIM(fp.designation) <> ''
            ORDER BY (
                fp.prix_net_ht /
                NULLIF(AVG(fp.prix_net_ht) OVER (PARTITION BY LOWER(TRIM(fp.designation))), 0)
            ) ASC
            LIMIT 100
            """
        ).fetchall()

    for row in rows:
        price_count = int(row["price_count"] or 0)
        avg_price = float(row["avg_price"] or 0)
        price = float(row["price"] or 0)
        if price_count < 2 or avg_price <= 0 or price > avg_price * 0.95:
            continue
        deals.append(
            {
                "item": row["item"],
                "supplier": row["supplier"],
                "saving": round((1 - price / avg_price) * 100, 2),
                "price": price,
                "average_price": round(avg_price, 2),
                "currency": row["currency"],
                "source": "stored_supplier_prices",
            }
        )

    return JSONResponse(
        {
            "inflation": [],
            "deals": deals[:25],
            "limitations": [
                "Inflation is withheld until dated price observations exist."
            ],
        }
    )

@router.get("/stats")
async def stats():
	"""
	Get global statistics from database.
	"""
	try:
		with get_connection() as conn:
			# Count imports by status
			imports_total = conn.execute("SELECT COUNT(*) FROM database_imports").fetchone()[0]
			imports_succeeded = conn.execute("SELECT COUNT(*) FROM database_imports WHERE status='succeeded'").fetchone()[0]
			imports_failed = conn.execute("SELECT COUNT(*) FROM database_imports WHERE status='failed'").fetchone()[0]
			imports_running = conn.execute("SELECT COUNT(*) FROM database_imports WHERE status='running'").fetchone()[0]
			
			# Count files, documents, devises
			files = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
			documents = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
			devises = conn.execute("SELECT COUNT(*) FROM devises").fetchone()[0]
			
			# Count line items and attributes
			line_items = conn.execute("SELECT COUNT(*) FROM line_items").fetchone()[0]
			attributes = conn.execute("SELECT COUNT(*) FROM fournisseur_produits").fetchone()[0]
		
		return JSONResponse({
			"devises": devises,
			"files": files,
			"documents": documents,
			"line_items": line_items,
			"attributes": attributes,
			"imports": imports_total,
			"imports_succeeded": imports_succeeded,
			"imports_failed": imports_failed,
			"imports_running": imports_running,
		})
	except Exception as e:
		return JSONResponse({
			"error": str(e),
			"devises": 0, "files": 0, "documents": 0, "line_items": 0, "attributes": 0,
			"imports": 0, "imports_succeeded": 0, "imports_failed": 0, "imports_running": 0
		}, status_code=500)

@router.get("/full-db")
async def get_full_db(
	q: str | None = None,
	project_id: int | None = None,
	anomaly_type: str | None = None,
	limit: int = Query(100, le=1000),
	offset: int = 0,
):
	"""
	Get a full database dump with optional filters.
	"""
	items = repo_unified.list_full_db(
		q=q,
		project_id=project_id,
		anomaly_type=anomaly_type,
		limit=limit,
		offset=offset,
	)
	return JSONResponse({"items": items})
