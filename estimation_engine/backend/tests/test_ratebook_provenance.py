import pytest

from app.repo_unified import _validate_ratebook_source_metadata


def test_ratebook_approval_accepts_file_provenance_and_currency():
    _validate_ratebook_source_metadata(
        {"source_file": "signed-ratebook.xlsx", "source_url": None, "currency_code": "MAD"}
    )


def test_ratebook_approval_accepts_url_provenance_and_currency():
    _validate_ratebook_source_metadata(
        {"source_file": None, "source_url": "https://supplier.example/rates", "currency_code": "EUR"}
    )


def test_ratebook_approval_rejects_missing_provenance():
    with pytest.raises(ValueError, match="provenance"):
        _validate_ratebook_source_metadata(
            {"source_file": None, "source_url": None, "currency_code": "MAD"}
        )


def test_ratebook_approval_rejects_missing_currency():
    with pytest.raises(ValueError, match="devise"):
        _validate_ratebook_source_metadata(
            {"source_file": "quote.xlsx", "source_url": None, "currency_code": None}
        )
