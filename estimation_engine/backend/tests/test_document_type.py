from app.repo_unified import _canonical_dossier_type, _infer_document_type


def test_infer_document_type_preserves_dpgf_and_bpu_identity():
    assert _infer_document_type({"source_file": "fr_dpgf_dce.xlsx"}, []) == "dpgf"
    assert _infer_document_type({"source_file": "marche_bpu.xlsx"}, []) == "bpu"
    assert _infer_document_type({"source_file": "bordereau_de_prix.xlsx"}, []) == "bpu"


def test_infer_document_type_keeps_generic_boq_when_no_dossier_marker():
    assert _infer_document_type({"source_file": "generic_boq.xlsx"}, []) == "boq"


def test_filename_dossier_marker_overrides_generic_body_terms():
    assert _infer_document_type(
        {"source_file": "rc-trx-parc-vaima.pdf", "notes": "rapport de poteau"},
        [],
    ) == "rc"
    assert _infer_document_type(
        {"source_file": "cctp-lot-1.pdf", "notes": "fiche technique poteau"},
        [],
    ) == "cctp"


def test_reglement_de_consultation_filename_is_rc():
    assert _infer_document_type(
        {
            "source_file": "eplefpa_reglement_de_consultation.pdf",
            "notes": "document de consultation",
        },
        [],
    ) == "rc"


def test_canonical_dossier_type_repairs_historical_generic_boq_rows():
    assert _canonical_dossier_type("boq", "fr_7449_dpgf_dce.xlsx") == "DPGF"
    assert _canonical_dossier_type("boq", "bpu_prix.xlsx") == "BPU"
    assert _canonical_dossier_type("quote", "ma_f2ab36cf3dbd1424_bpde.xlsx") == "BPU"
    assert _canonical_dossier_type("quote", "brd_des_prix.xlsx") == "BPU"
    assert _canonical_dossier_type("boq", "generic_boq.xlsx") == "BOQ"


def test_canonical_dossier_type_preserves_ccap_as_distinct_admin_document():
    assert _canonical_dossier_type("product_sheet", "03_ccap_portes_serrures.pdf") == "CCAP"
