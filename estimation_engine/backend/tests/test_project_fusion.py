from app.repo_unified import _fuse_project_snapshot


def test_project_fusion_preserves_document_lineage_and_sources():
    fused = _fuse_project_snapshot(
        {
            "documents": [
                {
                    "document_id": 11,
                    "original_filename": "rc.pdf",
                    "project_name": "AO 1",
                    "client_name": "Client A",
                    "ingestion_status": "parsed",
                },
                {
                    "document_id": 12,
                    "original_filename": "dpgf.xlsx",
                    "project_name": "AO 1",
                    "client_name": "Client A",
                    "ingestion_status": "parsed",
                },
            ],
            "line_items": [
                {
                    "line_item_id": 101,
                    "document_id": 11,
                    "description_raw": "Ciment",
                    "quantity": 10,
                    "unit_code": "u",
                    "line_total_ht": None,
                },
                {
                    "line_item_id": 102,
                    "document_id": 12,
                    "description_raw": "Ciment",
                    "quantity": 12,
                    "unit_code": "u",
                    "line_total_ht": None,
                },
            ],
        }
    )

    assert [source["document_id"] for source in fused["sources"]] == [11, 12]
    assert len(fused["lignes"]) == 2
    assert {line["source_document_id"] for line in fused["lignes"]} == {11, 12}
