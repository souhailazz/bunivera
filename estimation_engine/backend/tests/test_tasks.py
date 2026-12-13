from app.tasks import _classify_import_outcome, _parse_payload


def test_parse_payload_accepts_jsonb_dict_and_json_text():
    assert _parse_payload({"payload_json": {"supplier_name": "Destock Pro Maroc"}}) == {
        "supplier_name": "Destock Pro Maroc"
    }
    assert _parse_payload({"payload_json": '{"supplier_name":"Destock Pro Maroc"}'}) == {
        "supplier_name": "Destock Pro Maroc"
    }


def test_persisted_document_without_product_rows_is_partial_not_skipped():
    status, reasons = _classify_import_outcome(
        document_id=41,
        visible_api_rows=0,
        partial_reasons=[],
    )

    assert status == "partial"
    assert reasons == ["No extractable quote rows; source document persisted."]


def test_unpersisted_empty_import_remains_skipped():
    status, reasons = _classify_import_outcome(
        document_id=None,
        visible_api_rows=0,
        partial_reasons=[],
    )

    assert status == "skipped"
    assert reasons == []
