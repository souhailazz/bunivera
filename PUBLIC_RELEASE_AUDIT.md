# Public release staging audit

This folder is a clean source snapshot prepared for review before creating a new public repository. It does not inherit the private repository's Git history and has not been pushed or published.

## Included

- Root dossier intake API and worker.
- Bunivera web frontend.
- Estimation, supplier matching, customer knowledge and connector code.
- Excel extraction library and local Streamlit workbench.
- Docker definitions, launch scripts, source tests and component documentation.

## Excluded from this copy

- Real tender/customer folders (`ALYSSE` and `SOHAUS`), generated outputs and local workspace state.
- PostgreSQL backup/export, supplier-price CSV seed files and local issue/inventory CSVs. Redistribution rights and provenance have not been verified; seed prices should enter through customer-authorized imports.
- OCR model cache, benchmark artifacts, temporary runtime logs, Python/Node build caches and compiled executable.
- Historical backup snapshot, legacy unreferenced backend/frontend folders, pilot package contents, design exports and local archive.
- Historical readiness/environment reports that contain old product identifiers or machine-specific context.

The excluded material remains in the original local Bunivera folder. No source project data was deleted to prepare this snapshot.

## Changes made in this snapshot

- Removed the old employer/customer name, contact names, email domain and product-name references from active code and included tests.
- Replaced customer-specific supplier exclusion with optional `CUSTOMER_IDENTITY_MARKERS` configuration.
- Removed default supplier/client identity fabrication when a document does not identify one.
- Removed the old database username/password defaults; Compose now requires explicit database settings.
- Added `.env` ignore rules while retaining `.env.example`; experimental OCR routes remain disabled in the example.
- Removed old local-storage service naming and outdated hardcoded database examples.

## Verified

- Focused estimator extraction/supplier tests: 55 passed.
- Python source and test compilation completed.
- Both root and estimator Docker Compose files parse with required environment values supplied.
- Staged source scan found no old customer/agent identifiers and no tender documents, price CSVs, database exports, or compiled/cache artifacts.

## Decisions still required before publication

1. Apache-2.0 is now the proposed project license. Before publication, confirm the project owner has authority to apply it to all included project code. The existing private history has multiple contributors; their contribution rights and notices must be reviewed before making the new repository public.
2. Confirm the GitHub account/organization that will own the new repository. The existing private repository is owned by a different account and cannot be renamed by the currently authenticated account.
3. Review dependency/model licenses and bundled assets before representing the whole repository as redistributable. OCRia remains disabled and is not included as an approved commercial dependency.

This snapshot is a review artifact. The root Apache license applies to Bunivera project code whose contributors have authorized that license; separate component and model terms continue to apply.
