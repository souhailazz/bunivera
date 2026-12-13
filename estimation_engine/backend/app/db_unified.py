from __future__ import annotations

from .db import get_connection


def init_db_unified() -> None:
    """Create all unified-database tables if they do not yet exist."""
    try:
        with get_connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(482219904214)")
            conn.executescript(
            """
            -- ----------------------------------------------------------------
            -- Projects (Site/Dossier Grouping)
            -- ----------------------------------------------------------------
            CREATE TABLE IF NOT EXISTS projects (
                project_id           BIGSERIAL PRIMARY KEY,
                name                 TEXT NOT NULL UNIQUE,
                code                 TEXT,
                location             TEXT,
                budget_ht            NUMERIC(18,2),
                status               TEXT DEFAULT 'active', -- active|completed|archived
                created_at           TIMESTAMP DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_projects_name ON projects(name);

            -- ----------------------------------------------------------------
            -- Fournisseurs (suppliers)
            -- ----------------------------------------------------------------
            CREATE TABLE IF NOT EXISTS fournisseurs (
                id               TEXT PRIMARY KEY,
                nom              TEXT NOT NULL,
                ref_fournisseur  TEXT,           -- catalog/vendor reference code
                siret            TEXT,
                adresse          TEXT,
                ville            TEXT,
                code_postal      TEXT,
                telephone        TEXT,
                email            TEXT,
                site_web         TEXT,
                domaines         TEXT,           -- JSON array e.g. '["CVC","Plomberie"]'
                commerciaux      TEXT,           -- JSON array of sales reps
                notes            TEXT,
                source_file      TEXT,
                created_at       TEXT NOT NULL,
                updated_at       TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_fournisseurs_nom
                ON fournisseurs(nom);

            -- ----------------------------------------------------------------
            -- Fournisseur product catalogue
            -- ----------------------------------------------------------------
            CREATE TABLE IF NOT EXISTS fournisseur_produits (
                id               TEXT PRIMARY KEY,
                fournisseur_id   TEXT NOT NULL,
                reference        TEXT,
                designation      TEXT NOT NULL,
                marque           TEXT,
                categorie        TEXT,
                unite            TEXT,
                prix_unitaire_ht REAL,
                remise_pct       REAL,
                prix_net_ht      REAL,
                devise           TEXT NOT NULL DEFAULT 'EUR',
                specifications   TEXT,   -- JSON object
                source_file      TEXT,
                created_at       TEXT NOT NULL,
                details          TEXT,
                dimensions       TEXT,
                power            TEXT,
                pressure         TEXT,
                temperature      TEXT,
                FOREIGN KEY(fournisseur_id) REFERENCES fournisseurs(id)
                    ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_fp_fournisseur_id
                ON fournisseur_produits(fournisseur_id);
            CREATE INDEX IF NOT EXISTS idx_fp_designation
                ON fournisseur_produits(designation);
            CREATE INDEX IF NOT EXISTS idx_fp_marque
                ON fournisseur_produits(marque);

            -- ----------------------------------------------------------------
            -- Anciens Devises (historical quotes / estimates)
            -- ----------------------------------------------------------------
            CREATE TABLE IF NOT EXISTS devises (
                id           TEXT PRIMARY KEY,
                reference    TEXT,
                intitule     TEXT,
                client       TEXT,
                date_devis   TEXT,
                currency_code TEXT,
                source_url   TEXT,
                validity_date TEXT,
                tax_basis    TEXT,
                pricing_scope TEXT,
                pricing_kind  TEXT,
                pricing_approved BOOLEAN NOT NULL DEFAULT FALSE,
                pricing_approved_by TEXT,
                pricing_approved_at TEXT,
                pricing_approval_note TEXT,
                montant_ht   REAL,
                montant_ttc  REAL,
                statut       TEXT,   -- gagné|perdu|en_cours|archivé
                lot          TEXT,
                localisation TEXT,
                notes        TEXT,
                source_file  TEXT,
                created_at   TEXT NOT NULL,
                updated_at   TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_devises_client
                ON devises(client);
            CREATE INDEX IF NOT EXISTS idx_devises_reference
                ON devises(reference);

            -- ----------------------------------------------------------------
            -- Lignes de devis (quote line items)
            -- ----------------------------------------------------------------
            CREATE TABLE IF NOT EXISTS devise_lignes (
                id               TEXT PRIMARY KEY,
                devise_id        TEXT NOT NULL,
                numero_ligne     TEXT,
                chapitre         TEXT,
                sous_chapitre    TEXT,
                designation      TEXT,
                marque           TEXT,
                fournisseur_id   TEXT,   -- matched fournisseur (nullable)
                unite            TEXT,
                quantite         REAL,
                prix_unitaire_ht REAL,
                montant_ht       REAL,
                created_at       TEXT NOT NULL,
                details          TEXT,
                dimensions       TEXT,
                power            TEXT,
                pressure         TEXT,
                temperature      TEXT,
                FOREIGN KEY(devise_id) REFERENCES devises(id)
                    ON DELETE CASCADE,
                FOREIGN KEY(fournisseur_id) REFERENCES fournisseurs(id)
                    ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_dl_devise_id
                ON devise_lignes(devise_id);
            CREATE INDEX IF NOT EXISTS idx_dl_designation
                ON devise_lignes(designation);
            CREATE INDEX IF NOT EXISTS idx_dl_marque
                ON devise_lignes(marque);

            -- ----------------------------------------------------------------
            -- Import journal
            -- ----------------------------------------------------------------
            CREATE TABLE IF NOT EXISTS database_imports (
                id             TEXT PRIMARY KEY,
                import_type    TEXT NOT NULL,   -- fournisseur|devise|catalogue
                file_name      TEXT NOT NULL,
                relative_path  TEXT,
                payload_json   JSONB,
                status         TEXT NOT NULL,   -- queued|running|succeeded|failed
                rows_imported  INTEGER,
                error_text     TEXT,
                api_key_used   INTEGER NOT NULL DEFAULT 0,   -- 0|1
                created_at     TEXT NOT NULL,
                finished_at    TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_imports_status
                ON database_imports(status);
            CREATE INDEX IF NOT EXISTS idx_imports_type
                ON database_imports(import_type);

            -- ----------------------------------------------------------------
            -- Canonical ingestion model
            -- ----------------------------------------------------------------
            CREATE TABLE IF NOT EXISTS files (
                file_id                BIGSERIAL PRIMARY KEY,
                source_name            TEXT,
                original_filename      TEXT NOT NULL,
                file_type              TEXT,
                mime_type              TEXT,
                file_hash              TEXT UNIQUE,
                language_code          TEXT,
                page_count             INT,
                sheet_count            INT,
                ingestion_status       TEXT,
                ocr_used               BOOLEAN DEFAULT FALSE,
                ocr_confidence         NUMERIC(5,2),
                parse_confidence       NUMERIC(5,2),
                detail_status          TEXT,
                created_at             TIMESTAMP DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_files_status
                ON files(ingestion_status);
            CREATE INDEX IF NOT EXISTS idx_files_filename
                ON files(original_filename);

            CREATE TABLE IF NOT EXISTS documents (
                document_id            BIGSERIAL PRIMARY KEY,
                file_id                BIGINT NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                project_id             BIGINT REFERENCES projects(project_id) ON DELETE SET NULL,
                document_type          TEXT NOT NULL,
                supplier_name          TEXT,
                client_name            TEXT,
                project_name           TEXT,
                project_code           TEXT,
                document_number        TEXT,
                reference_code         TEXT,
                version_label          TEXT,
                issue_date             DATE,
                validity_date          DATE,
                currency_code          TEXT,
                payment_terms          TEXT,
                delivery_terms         TEXT,
                incoterms              TEXT,
                total_ht               NUMERIC(18,2),
                total_tva              NUMERIC(18,2),
                total_ttc              NUMERIC(18,2),
                net_to_pay             NUMERIC(18,2),
                raw_summary            TEXT,
                created_at             TIMESTAMP DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_documents_file_id
                ON documents(file_id);
            CREATE INDEX IF NOT EXISTS idx_documents_type
                ON documents(document_type);
            CREATE INDEX IF NOT EXISTS idx_documents_reference
                ON documents(reference_code);

            CREATE TABLE IF NOT EXISTS document_sections (
                section_id             BIGSERIAL PRIMARY KEY,
                document_id            BIGINT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
                parent_section_id      BIGINT REFERENCES document_sections(section_id) ON DELETE SET NULL,
                section_code           TEXT,
                section_name           TEXT NOT NULL,
                page_start             INT,
                page_end               INT,
                sort_order             INT
            );

            CREATE INDEX IF NOT EXISTS idx_sections_document_id
                ON document_sections(document_id);

            CREATE TABLE IF NOT EXISTS line_items (
                line_item_id           BIGSERIAL PRIMARY KEY,
                document_id            BIGINT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
                section_id             BIGINT REFERENCES document_sections(section_id) ON DELETE SET NULL,
                line_type              TEXT NOT NULL,
                item_ref               TEXT,
                manufacturer           TEXT,
                brand                  TEXT,
                series_name            TEXT,
                model_name             TEXT,
                description_raw        TEXT NOT NULL,
                description_norm       TEXT,
                unit_code              TEXT,
                quantity               NUMERIC(18,4),
                unit_price_ht          NUMERIC(18,2),
                line_total_ht          NUMERIC(18,2),
                vat_rate               NUMERIC(5,2),
                page_no                INT,
                row_no                 INT,
                is_optional            BOOLEAN DEFAULT FALSE,
                is_variant             BOOLEAN DEFAULT FALSE,
                has_math_error         BOOLEAN DEFAULT FALSE,
                has_price_anomaly      BOOLEAN DEFAULT FALSE,
                raw_extracted_total    NUMERIC(18,2),
                price_flag             TEXT,
                price_note             TEXT,
                math_note              TEXT,
                name_flag              TEXT,
                name_note              TEXT,
                parent_line_item_id    BIGINT REFERENCES line_items(line_item_id) ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_line_items_document_id
                ON line_items(document_id);
            CREATE INDEX IF NOT EXISTS idx_line_items_section_id
                ON line_items(section_id);
            CREATE INDEX IF NOT EXISTS idx_line_items_item_ref
                ON line_items(item_ref);
            CREATE INDEX IF NOT EXISTS idx_line_items_brand
                ON line_items(brand);
            CREATE INDEX IF NOT EXISTS idx_line_items_description
                ON line_items(description_norm);

            CREATE TABLE IF NOT EXISTS attributes (
                attribute_id           BIGSERIAL PRIMARY KEY,
                entity_type            TEXT NOT NULL,
                entity_id              BIGINT NOT NULL,
                attribute_group        TEXT,
                attribute_name         TEXT NOT NULL,
                attribute_name_raw     TEXT,
                value_text             TEXT,
                value_number           NUMERIC(18,6),
                value_boolean          BOOLEAN,
                value_date             DATE,
                unit_code              TEXT,
                value_json             JSONB,
                source_page            INT,
                source_excerpt         TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_attributes_entity
                ON attributes(entity_type, entity_id);
            CREATE INDEX IF NOT EXISTS idx_attributes_name
                ON attributes(attribute_name);
            CREATE INDEX IF NOT EXISTS idx_attributes_unit
                ON attributes(unit_code);

            CREATE TABLE IF NOT EXISTS entity_links (
                link_id                BIGSERIAL PRIMARY KEY,
                from_entity_type       TEXT NOT NULL,
                from_entity_id         BIGINT NOT NULL,
                to_entity_type         TEXT NOT NULL,
                to_entity_id           BIGINT NOT NULL,
                link_type              TEXT NOT NULL,
                confidence_score       NUMERIC(5,2)
            );

            CREATE INDEX IF NOT EXISTS idx_entity_links_from
                ON entity_links(from_entity_type, from_entity_id);
            CREATE INDEX IF NOT EXISTS idx_entity_links_to
                ON entity_links(to_entity_type, to_entity_id);

            CREATE TABLE IF NOT EXISTS ingestion_runs (
                run_id                 BIGSERIAL PRIMARY KEY,
                file_id                BIGINT NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                parser_name            TEXT,
                parser_version         TEXT,
                started_at             TIMESTAMP,
                ended_at               TIMESTAMP,
                status                 TEXT,
                rows_extracted         INT,
                warnings_json          JSONB,
                errors_json            JSONB
            );

            CREATE INDEX IF NOT EXISTS idx_ingestion_runs_file_id
                ON ingestion_runs(file_id);
            CREATE INDEX IF NOT EXISTS idx_ingestion_runs_status
                ON ingestion_runs(status);

            -- ----------------------------------------------------------------
            -- Brands (Manufacturers)
            -- ----------------------------------------------------------------
            CREATE TABLE IF NOT EXISTS brands (
                brand_id             BIGSERIAL PRIMARY KEY,
                name                 TEXT NOT NULL UNIQUE,
                norm_name            TEXT NOT NULL UNIQUE,
                category             TEXT,
                logo_url             TEXT,
                website              TEXT,
                description          TEXT,
                created_at           TIMESTAMP DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_brands_norm_name
                ON brands(norm_name);

            CREATE TABLE IF NOT EXISTS source_spans (
                span_id                BIGSERIAL PRIMARY KEY,
                entity_type            TEXT NOT NULL,
                entity_id              BIGINT NOT NULL,
                file_id                BIGINT NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
                page_no                INT,
                sheet_name             TEXT,
                cell_range             TEXT,
                text_snippet           TEXT,
                bbox_json              JSONB
            );

            CREATE INDEX IF NOT EXISTS idx_source_spans_entity
                ON source_spans(entity_type, entity_id);
            CREATE INDEX IF NOT EXISTS idx_source_spans_file_id
                ON source_spans(file_id);

            CREATE TABLE IF NOT EXISTS product_embeddings (
                id                    TEXT PRIMARY KEY,
                product_id            TEXT NOT NULL,
                embedding_json        JSONB,
                embedding_model       TEXT NOT NULL,
                normalized_text       TEXT NOT NULL,
                source_text           TEXT NOT NULL,
                created_at            TEXT NOT NULL,
                updated_at            TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_product_embeddings_product_model
                ON product_embeddings(product_id, embedding_model);
            CREATE INDEX IF NOT EXISTS idx_product_embeddings_normalized
                ON product_embeddings(normalized_text);

            CREATE TABLE IF NOT EXISTS search_aliases (
                id                         TEXT PRIMARY KEY,
                user_id                    TEXT,
                session_id                 TEXT,
                failed_query               TEXT NOT NULL,
                successful_query           TEXT NOT NULL,
                normalized_failed_query    TEXT NOT NULL,
                normalized_successful_query TEXT NOT NULL,
                product_id                 TEXT,
                supplier_id                TEXT,
                hit_count                  INTEGER NOT NULL DEFAULT 1,
                created_at                 TEXT NOT NULL,
                updated_at                 TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_search_aliases_failed
                ON search_aliases(normalized_failed_query);
            CREATE INDEX IF NOT EXISTS idx_search_aliases_scope
                ON search_aliases(user_id, session_id);

            CREATE TABLE IF NOT EXISTS chat_sessions (
                id             TEXT PRIMARY KEY,
                user_id        TEXT,
                title          TEXT,
                created_at     TEXT NOT NULL,
                updated_at     TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_chat_sessions_user
                ON chat_sessions(user_id);

            CREATE TABLE IF NOT EXISTS chat_messages (
                id             TEXT PRIMARY KEY,
                session_id     TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
                role           TEXT NOT NULL,
                content        TEXT NOT NULL,
                metadata       JSONB,
                created_at     TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_chat_messages_session
                ON chat_messages(session_id, created_at);

            CREATE TABLE IF NOT EXISTS cps_requirements (
                id                     TEXT PRIMARY KEY,
                document_id            BIGINT REFERENCES documents(document_id) ON DELETE SET NULL,
                dossier_id             TEXT,
                designation            TEXT NOT NULL,
                normalized_designation TEXT NOT NULL,
                quantity               NUMERIC(18,4),
                unit                   TEXT,
                location               TEXT,
                confidence             NUMERIC(5,2),
                source_span_id         BIGINT REFERENCES source_spans(span_id) ON DELETE SET NULL,
                metadata               JSONB,
                created_at             TEXT NOT NULL,
                updated_at             TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_cps_requirements_document
                ON cps_requirements(document_id);
            CREATE INDEX IF NOT EXISTS idx_cps_requirements_normalized
                ON cps_requirements(normalized_designation);

            CREATE TABLE IF NOT EXISTS requirement_matches (
                id              TEXT PRIMARY KEY,
                requirement_id  TEXT NOT NULL REFERENCES cps_requirements(id) ON DELETE CASCADE,
                product_id      TEXT,
                supplier_id     TEXT,
                line_item_id    BIGINT,
                score           NUMERIC(8,4) NOT NULL,
                match_type      TEXT NOT NULL,
                explanation     TEXT,
                metadata        JSONB,
                created_at      TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_requirement_matches_requirement
                ON requirement_matches(requirement_id);
            CREATE INDEX IF NOT EXISTS idx_requirement_matches_product
                ON requirement_matches(product_id);

            CREATE TABLE IF NOT EXISTS extracted_specs (
                id                  TEXT PRIMARY KEY,
                entity_type         TEXT NOT NULL,
                entity_id           TEXT NOT NULL,
                attribute_id        BIGINT,
                spec_type           TEXT NOT NULL,
                value_text          TEXT,
                unit_code           TEXT,
                raw_match           TEXT,
                normalized_value    TEXT,
                confidence          NUMERIC(5,2),
                source_document     TEXT,
                source_page         INT,
                source_row          INT,
                source_span_id      BIGINT REFERENCES source_spans(span_id) ON DELETE SET NULL,
                validation_status   TEXT NOT NULL,
                rejection_reason    TEXT,
                metadata            JSONB,
                created_at          TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_extracted_specs_entity
                ON extracted_specs(entity_type, entity_id);
            CREATE INDEX IF NOT EXISTS idx_extracted_specs_status
                ON extracted_specs(validation_status);
            CREATE INDEX IF NOT EXISTS idx_extracted_specs_type
                ON extracted_specs(spec_type);

            CREATE TABLE IF NOT EXISTS repair_issues (
                issue_id BIGSERIAL PRIMARY KEY,
                issue_category TEXT NOT NULL,
                table_name TEXT NOT NULL,
                row_id TEXT NOT NULL,
                column_name TEXT,
                diagnosis TEXT NOT NULL,
                fix_sql TEXT NOT NULL,
                fix_status TEXT NOT NULL DEFAULT 'GENERATED',
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS line_item_staging (
                staging_id BIGSERIAL PRIMARY KEY,
                file_id BIGINT REFERENCES files(file_id) ON DELETE CASCADE,
                document_id BIGINT REFERENCES documents(document_id) ON DELETE CASCADE,
                source_file TEXT,
                row_no INT,
                raw_line JSONB NOT NULL,
                rejection_reasons TEXT NOT NULL,
                confidence NUMERIC(5,2),
                created_at TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS line_item_review_events (
                event_id       BIGSERIAL PRIMARY KEY,
                line_item_id   BIGINT NOT NULL REFERENCES line_items(line_item_id) ON DELETE CASCADE,
                project_id     BIGINT REFERENCES projects(project_id) ON DELETE CASCADE,
                reviewer_id    TEXT NOT NULL,
                action         TEXT NOT NULL,
                previous_values JSONB,
                new_values      JSONB,
                reason         TEXT,
                created_at     TIMESTAMP DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_review_events_line_item
                ON line_item_review_events(line_item_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_review_events_project
                ON line_item_review_events(project_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS requirement_review_events (
                event_id        BIGSERIAL PRIMARY KEY,
                requirement_id  TEXT NOT NULL REFERENCES cps_requirements(id) ON DELETE CASCADE,
                project_id      BIGINT REFERENCES projects(project_id) ON DELETE CASCADE,
                reviewer_id     TEXT NOT NULL,
                action          TEXT NOT NULL,
                previous_values JSONB,
                new_values      JSONB,
                reason          TEXT,
                created_at      TIMESTAMP DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_review_events_requirement
                ON requirement_review_events(requirement_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_review_events_requirement_project
                ON requirement_review_events(project_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS estimate_runs (
                estimate_id       TEXT PRIMARY KEY,
                project_id        BIGINT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                status             TEXT NOT NULL,
                target_currency    TEXT,
                config_json        JSONB,
                subtotal_ht        NUMERIC(18,2),
                total_cost_ht      NUMERIC(18,2),
                total_sell_ht      NUMERIC(18,2),
                price_coverage     NUMERIC(8,4),
                auto_processed_ratio NUMERIC(8,4),
                warnings_json      JSONB,
                created_at         TIMESTAMP DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS estimate_lines (
                estimate_line_id   BIGSERIAL PRIMARY KEY,
                estimate_id        TEXT NOT NULL REFERENCES estimate_runs(estimate_id) ON DELETE CASCADE,
                line_item_id       BIGINT REFERENCES line_items(line_item_id) ON DELETE SET NULL,
                product_id         TEXT,
                supplier_id        TEXT,
                source_file        TEXT,
                source_url         TEXT,
                price_valid_until  TEXT,
                price_basis        TEXT,
                pricing_scope      TEXT,
                pricing_kind       TEXT,
                source_price_ht    NUMERIC(18,4),
                source_price_unit  TEXT,
                conversion_factor  NUMERIC(18,8),
                conversion_note    TEXT,
                source_page        INT,
                source_row         INT,
                source_span_id     BIGINT,
                source_sheet       TEXT,
                source_cell_range  TEXT,
                source_evidence    TEXT,
                candidate_alternatives JSONB,
                designation       TEXT NOT NULL,
                quantity           NUMERIC(18,4),
                unit_code          TEXT,
                unit_price_ht      NUMERIC(18,2),
                currency           TEXT,
                line_total_ht      NUMERIC(18,2),
                automation_status  TEXT NOT NULL,
                match_score        NUMERIC(8,4),
                match_reasons      JSONB,
                warnings_json      JSONB,
                cost_breakdown     JSONB,
                review_status      TEXT NOT NULL DEFAULT 'pending',
                reviewed_by        TEXT,
                reviewed_at        TIMESTAMP,
                review_note        TEXT,
                created_at         TIMESTAMP DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_estimate_runs_project
                ON estimate_runs(project_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_estimate_lines_estimate
                ON estimate_lines(estimate_id);

            CREATE TABLE IF NOT EXISTS project_automation_runs (
                automation_run_id TEXT PRIMARY KEY,
                project_id        BIGINT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                estimate_id        TEXT REFERENCES estimate_runs(estimate_id) ON DELETE SET NULL,
                status             TEXT NOT NULL,
                document_ids      JSONB,
                result_json       JSONB,
                warnings_json     JSONB,
                created_at        TIMESTAMP DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_project_automation_runs_project
                ON project_automation_runs(project_id, created_at DESC);

            -- ----------------------------------------------------------------
            -- Public regional construction benchmarks
            -- ----------------------------------------------------------------
            -- These are macro reference indicators, not BOQ unit rates.  They
            -- are deliberately stored separately from supplier products and
            -- approved work-rate sources so the estimator cannot price a line
            -- from them by accident.
            CREATE TABLE IF NOT EXISTS regional_benchmarks (
                benchmark_id      BIGSERIAL PRIMARY KEY,
                source_dataset    TEXT NOT NULL,
                source_url        TEXT NOT NULL,
                license_name      TEXT NOT NULL,
                attribution       TEXT NOT NULL,
                region            TEXT NOT NULL,
                building_type     TEXT NOT NULL,
                standing          TEXT NOT NULL,
                trade             TEXT NOT NULL,
                year              INTEGER NOT NULL,
                cost_dh            NUMERIC(18,2) NOT NULL,
                unit_basis        TEXT NOT NULL DEFAULT 'DH/m²',
                imported_at       TIMESTAMP NOT NULL DEFAULT NOW(),
                raw_row           JSONB,
                UNIQUE (source_url, region, building_type, standing, trade, year)
            );

            CREATE INDEX IF NOT EXISTS idx_regional_benchmarks_lookup
                ON regional_benchmarks(region, building_type, standing, trade, year);

            -- ----------------------------------------------------------------
            -- Public material price references (not supplier quotes)
            -- ----------------------------------------------------------------
            -- This layer preserves public benchmark values and evidence tiers
            -- without making them eligible for automatic BOQ pricing. It is
            -- intentionally separate from fournisseur_produits and devises:
            -- the source provides no supplier identity and may contain
            -- indicative or estimated values.
            CREATE TABLE IF NOT EXISTS public_material_benchmarks (
                material_id              TEXT PRIMARY KEY,
                source_dataset            TEXT NOT NULL,
                source_url                TEXT NOT NULL,
                source_version            TEXT,
                license_name              TEXT NOT NULL,
                attribution               TEXT NOT NULL,
                reference_code            TEXT NOT NULL,
                name                      TEXT NOT NULL,
                normalized_name           TEXT NOT NULL,
                family                    TEXT,
                sales_unit                TEXT,
                reference_unit            TEXT,
                quantity_per_sale_unit   NUMERIC(18,6),
                price_ht_min              NUMERIC(18,4),
                price_ht_median           NUMERIC(18,4),
                price_ht_max              NUMERIC(18,4),
                currency                  TEXT NOT NULL,
                zone_base                 TEXT,
                evidence_level            TEXT NOT NULL,
                reliability               TEXT,
                methodology               TEXT,
                observation_count         INTEGER,
                supplier_count            INTEGER,
                date_data                 TEXT,
                date_nature               TEXT,
                detail_url                TEXT,
                raw_record                JSONB NOT NULL,
                imported_at               TIMESTAMP NOT NULL DEFAULT NOW(),
                UNIQUE (source_url, source_version, reference_code)
            );

            CREATE INDEX IF NOT EXISTS idx_public_material_benchmarks_name
                ON public_material_benchmarks(normalized_name);
            CREATE INDEX IF NOT EXISTS idx_public_material_benchmarks_family
                ON public_material_benchmarks(family);
            CREATE INDEX IF NOT EXISTS idx_public_material_benchmarks_evidence
                ON public_material_benchmarks(evidence_level);

            -- ----------------------------------------------------------------
            -- Approved construction-work ratebook
            -- ----------------------------------------------------------------
            -- This is intentionally separate from supplier products and macro
            -- regional benchmarks. A row is eligible only after an operator
            -- has supplied explicit source provenance and approved it.
            CREATE TABLE IF NOT EXISTS construction_work_rates (
                work_rate_id          TEXT PRIMARY KEY,
                code                  TEXT,
                designation           TEXT NOT NULL,
                normalized_text      TEXT NOT NULL,
                unit_code             TEXT NOT NULL,
                region                TEXT,
                currency_code        TEXT NOT NULL,
                unit_rate_ht         NUMERIC(18,4) NOT NULL,
                pricing_kind         TEXT NOT NULL DEFAULT 'installed_work',
                work_rate_components JSONB NOT NULL DEFAULT '[]'::jsonb,
                source_file           TEXT,
                source_url            TEXT,
                source_page           INT,
                source_row            INT,
                source_basis          TEXT NOT NULL,
                valid_from            TEXT,
                valid_until           TEXT,
                approved              BOOLEAN NOT NULL DEFAULT FALSE,
                approved_by           TEXT,
                approved_at           TIMESTAMP,
                created_at            TIMESTAMP NOT NULL DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_work_rates_lookup
                ON construction_work_rates(unit_code, region, approved);
            CREATE INDEX IF NOT EXISTS idx_work_rates_text
                ON construction_work_rates(normalized_text);

            -- Customer-owned knowledge is deliberately separate from legacy
            -- global catalogues. Legacy rows are never assigned to a tenant.
            CREATE TABLE IF NOT EXISTS customer_tenants (
                tenant_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS customer_users (
                user_id TEXT PRIMARY KEY,
                email TEXT UNIQUE,
                display_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE TABLE IF NOT EXISTS customer_memberships (
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES customer_users(user_id) ON DELETE CASCADE,
                role TEXT NOT NULL CHECK (role IN ('owner','admin','estimator','reviewer','viewer','integrator')),
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','revoked')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (tenant_id,user_id)
            );
            CREATE INDEX IF NOT EXISTS idx_customer_membership_user ON customer_memberships(user_id,status);
            CREATE TABLE IF NOT EXISTS customer_api_keys (
                key_hash TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                user_id TEXT REFERENCES customer_users(user_id) ON DELETE CASCADE,
                key_name TEXT NOT NULL DEFAULT 'default',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                revoked_at TIMESTAMPTZ
            );
            ALTER TABLE customer_api_keys ADD COLUMN IF NOT EXISTS user_id TEXT REFERENCES customer_users(user_id) ON DELETE CASCADE;
            ALTER TABLE customer_api_keys ADD COLUMN IF NOT EXISTS key_name TEXT NOT NULL DEFAULT 'default';
            CREATE INDEX IF NOT EXISTS idx_customer_keys_tenant ON customer_api_keys(tenant_id);
            CREATE TABLE IF NOT EXISTS customer_sessions (
                session_hash TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                csrf_token TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                expires_at TIMESTAMPTZ NOT NULL,
                revoked_at TIMESTAMPTZ,
                FOREIGN KEY (tenant_id,user_id) REFERENCES customer_memberships(tenant_id,user_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_customer_sessions_expiry ON customer_sessions(expires_at) WHERE revoked_at IS NULL;
            CREATE TABLE IF NOT EXISTS customer_knowledge_sources (
                source_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                source_name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_url TEXT,
                connector_type TEXT,
                connector_key TEXT,
                content_sha256 TEXT NOT NULL,
                imported_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (tenant_id, content_sha256, source_type)
            );
            CREATE INDEX IF NOT EXISTS idx_customer_sources_tenant ON customer_knowledge_sources(tenant_id);
            ALTER TABLE customer_knowledge_sources ADD COLUMN IF NOT EXISTS connector_type TEXT;
            ALTER TABLE customer_knowledge_sources ADD COLUMN IF NOT EXISTS connector_key TEXT;
            CREATE INDEX IF NOT EXISTS idx_customer_sources_connector
                ON customer_knowledge_sources(tenant_id,connector_type,connector_key,source_type);
            CREATE TABLE IF NOT EXISTS customer_knowledge_items (
                item_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                source_id TEXT NOT NULL REFERENCES customer_knowledge_sources(source_id) ON DELETE CASCADE,
                source_row INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('supplier_catalogue','historical_quote','labor_rate','installed_work_rate')),
                supplier_name TEXT,
                external_ref TEXT,
                designation TEXT NOT NULL,
                unit TEXT,
                quantity NUMERIC(18,4),
                price_ht NUMERIC(18,4),
                list_price_ht NUMERIC(18,4),
                discount_pct NUMERIC(7,4),
                currency TEXT,
                specifications JSONB NOT NULL DEFAULT '{}'::jsonb,
                source_url TEXT,
                valid_until DATE,
                approval_status TEXT NOT NULL DEFAULT 'pending' CHECK (approval_status IN ('pending','approved','rejected')),
                approval_source TEXT NOT NULL DEFAULT 'manual' CHECK (approval_source IN ('manual','source_policy','none')),
                approved_by TEXT,
                approved_at TIMESTAMPTZ,
                approval_reason TEXT,
                external_key TEXT NOT NULL,
                row_sha256 TEXT NOT NULL,
                search_vector TSVECTOR GENERATED ALWAYS AS (
                    to_tsvector('simple', coalesce(designation,'') || ' ' || coalesce(external_ref,'') || ' ' || coalesce(specifications::text,''))
                ) STORED,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (tenant_id, source_id, source_row),
                UNIQUE (tenant_id, kind, external_key)
            );
            CREATE INDEX IF NOT EXISTS idx_customer_items_tenant_kind ON customer_knowledge_items(tenant_id, kind);
            CREATE INDEX IF NOT EXISTS idx_customer_items_tenant_created
                ON customer_knowledge_items(tenant_id,created_at DESC,item_id DESC);
            ALTER TABLE customer_knowledge_items ADD COLUMN IF NOT EXISTS approval_source TEXT NOT NULL DEFAULT 'manual';
            ALTER TABLE customer_knowledge_items ADD COLUMN IF NOT EXISTS approval_reason TEXT;
            CREATE UNIQUE INDEX IF NOT EXISTS idx_customer_items_tenant_id_unique
                ON customer_knowledge_items(tenant_id,item_id);
            CREATE TABLE IF NOT EXISTS customer_knowledge_aliases (
                alias_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                item_id TEXT NOT NULL,
                alias_text TEXT NOT NULL,
                normalized_alias TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                search_vector TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', alias_text)) STORED,
                UNIQUE (tenant_id, normalized_alias),
                FOREIGN KEY (tenant_id,item_id) REFERENCES customer_knowledge_items(tenant_id,item_id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_customer_alias_search ON customer_knowledge_aliases USING GIN(search_vector);
            CREATE INDEX IF NOT EXISTS idx_customer_alias_item ON customer_knowledge_aliases(tenant_id,item_id);
            ALTER TABLE customer_knowledge_items ADD COLUMN IF NOT EXISTS search_vector TSVECTOR GENERATED ALWAYS AS (
                to_tsvector('simple', coalesce(designation,'') || ' ' || coalesce(external_ref,'') || ' ' || coalesce(specifications::text,''))
            ) STORED;
            CREATE INDEX IF NOT EXISTS idx_customer_items_search_vector ON customer_knowledge_items USING GIN(search_vector);
            CREATE INDEX IF NOT EXISTS idx_customer_items_tenant_reference ON customer_knowledge_items(tenant_id, external_ref);
            ALTER TABLE customer_knowledge_items ADD COLUMN IF NOT EXISTS list_price_ht NUMERIC(18,4);
            ALTER TABLE customer_knowledge_items ADD COLUMN IF NOT EXISTS discount_pct NUMERIC(7,4);
            ALTER TABLE customer_knowledge_items ADD COLUMN IF NOT EXISTS embedding_json JSONB;
            ALTER TABLE customer_knowledge_items ADD COLUMN IF NOT EXISTS embedding_model TEXT;
            ALTER TABLE customer_knowledge_items ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
            CREATE INDEX IF NOT EXISTS idx_customer_items_embedding_version
                ON customer_knowledge_items(tenant_id,embedding_model,updated_at DESC)
                WHERE embedding_json IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_customer_items_embedding_scan
                ON customer_knowledge_items(tenant_id,embedding_model,item_id)
                WHERE embedding_json IS NOT NULL;
            CREATE TABLE IF NOT EXISTS customer_sync_runs (
                run_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                connector_type TEXT NOT NULL,
                source_id TEXT,
                status TEXT NOT NULL,
                rows_seen INTEGER NOT NULL DEFAULT 0,
                rows_imported INTEGER NOT NULL DEFAULT 0,
                rows_rejected INTEGER NOT NULL DEFAULT 0,
                error_summary TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            ALTER TABLE customer_sync_runs ADD COLUMN IF NOT EXISTS connector_key TEXT;
            ALTER TABLE customer_sync_runs ADD COLUMN IF NOT EXISTS cursor_in TEXT;
            ALTER TABLE customer_sync_runs ADD COLUMN IF NOT EXISTS cursor_out TEXT;
            CREATE INDEX IF NOT EXISTS idx_customer_sync_tenant ON customer_sync_runs(tenant_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS customer_connector_states (
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                connector_key TEXT NOT NULL,
                connector_type TEXT NOT NULL CHECK (connector_type IN ('odoo','rest','sql')),
                source_url TEXT NOT NULL,
                knowledge_kind TEXT NOT NULL,
                cursor_value TEXT,
                field_map_sha256 TEXT,
                auto_sync_minutes INTEGER,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (tenant_id,connector_key)
            );
            ALTER TABLE customer_connector_states ADD COLUMN IF NOT EXISTS field_map_sha256 TEXT;
            ALTER TABLE customer_connector_states ADD COLUMN IF NOT EXISTS auto_sync_minutes INTEGER;
            CREATE INDEX IF NOT EXISTS idx_customer_connector_sync_due
                ON customer_connector_states(updated_at)
                WHERE auto_sync_minutes IS NOT NULL;
            CREATE TABLE IF NOT EXISTS customer_source_trust_events (
                policy_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                connector_key TEXT NOT NULL,
                connector_type TEXT NOT NULL CHECK (connector_type IN ('odoo','rest','sql')),
                knowledge_kind TEXT NOT NULL CHECK (knowledge_kind IN ('supplier_catalogue','historical_quote','labor_rate','installed_work_rate')),
                action TEXT NOT NULL CHECK (action IN ('trust','revoke')),
                reason TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_customer_source_trust_history
                ON customer_source_trust_events(tenant_id,connector_key,knowledge_kind,created_at DESC);
            CREATE TABLE IF NOT EXISTS customer_connector_secrets (
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                connector_key TEXT NOT NULL,
                connector_type TEXT NOT NULL CHECK (connector_type IN ('odoo','rest','sql')),
                ciphertext BYTEA NOT NULL,
                created_by TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (tenant_id,connector_key)
            );
            CREATE INDEX IF NOT EXISTS idx_customer_connector_secrets_tenant
                ON customer_connector_secrets(tenant_id,updated_at DESC);
            CREATE TABLE IF NOT EXISTS customer_dossiers (
                dossier_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (tenant_id, dossier_id)
            );
            CREATE INDEX IF NOT EXISTS idx_customer_dossiers_tenant ON customer_dossiers(tenant_id, created_at DESC);
            CREATE TABLE IF NOT EXISTS customer_tender_uploads (
                tender_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                dossier_id TEXT REFERENCES customer_dossiers(dossier_id) ON DELETE CASCADE,
                source_name TEXT NOT NULL,
                source_sha256 TEXT NOT NULL,
                source_bytes BYTEA NOT NULL,
                extracted_lines JSONB NOT NULL,
                analysis_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (tenant_id, source_sha256)
            );
            CREATE INDEX IF NOT EXISTS idx_customer_tenders_tenant ON customer_tender_uploads(tenant_id);
            ALTER TABLE customer_tender_uploads ADD COLUMN IF NOT EXISTS analysis_json JSONB NOT NULL DEFAULT '{}'::jsonb;
            ALTER TABLE customer_tender_uploads ADD COLUMN IF NOT EXISTS dossier_id TEXT REFERENCES customer_dossiers(dossier_id) ON DELETE CASCADE;
            INSERT INTO customer_dossiers (dossier_id,tenant_id,name)
            SELECT tender_id,tenant_id,source_name FROM customer_tender_uploads
            WHERE dossier_id IS NULL ON CONFLICT (dossier_id) DO NOTHING;
            UPDATE customer_tender_uploads SET dossier_id=tender_id WHERE dossier_id IS NULL;
            CREATE INDEX IF NOT EXISTS idx_customer_uploads_dossier ON customer_tender_uploads(tenant_id,dossier_id,created_at);
            CREATE TABLE IF NOT EXISTS customer_dossier_line_corrections (
                correction_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES customer_tenants(tenant_id) ON DELETE CASCADE,
                dossier_id TEXT NOT NULL REFERENCES customer_dossiers(dossier_id) ON DELETE CASCADE,
                tender_id TEXT NOT NULL REFERENCES customer_tender_uploads(tender_id) ON DELETE CASCADE,
                line_key TEXT NOT NULL,
                revision INTEGER NOT NULL,
                previous_values JSONB NOT NULL,
                corrected_values JSONB NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
                changed_by TEXT NOT NULL REFERENCES customer_users(user_id),
                reviewed_by TEXT REFERENCES customer_users(user_id),
                reviewed_at TIMESTAMPTZ,
                review_reason TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (tenant_id,line_key,revision)
            );
            CREATE INDEX IF NOT EXISTS idx_customer_line_corrections_dossier ON customer_dossier_line_corrections(tenant_id,dossier_id,line_key,revision DESC);
            CREATE TABLE IF NOT EXISTS customer_estimate_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL,
                dossier_id TEXT NOT NULL,
                version INTEGER NOT NULL CHECK (version > 0),
                created_by TEXT NOT NULL,
                created_by_name TEXT NOT NULL,
                currency TEXT NOT NULL,
                auto_priced_lines INTEGER NOT NULL,
                unresolved_lines INTEGER NOT NULL,
                subtotal_priced_ht NUMERIC(18,4) NOT NULL,
                source_manifest JSONB NOT NULL DEFAULT '[]'::jsonb,
                estimate_payload JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (tenant_id,dossier_id,version),
                FOREIGN KEY (tenant_id,dossier_id) REFERENCES customer_dossiers(tenant_id,dossier_id) ON DELETE CASCADE
            );
            ALTER TABLE customer_estimate_snapshots ADD COLUMN IF NOT EXISTS created_by_name TEXT NOT NULL DEFAULT '';
            ALTER TABLE customer_estimate_snapshots DROP CONSTRAINT IF EXISTS customer_estimate_snapshots_tenant_id_created_by_fkey;
            UPDATE customer_estimate_snapshots s SET created_by_name=u.display_name
            FROM customer_users u WHERE s.created_by_name='' AND s.created_by=u.user_id;
            CREATE INDEX IF NOT EXISTS idx_customer_estimate_snapshots_dossier
                ON customer_estimate_snapshots(tenant_id,dossier_id,version DESC);
            """
            )
            # ----------------------------------------------------------------
            # Live migrations — add new columns to existing deployments
            # ----------------------------------------------------------------
            def _col_exists(table: str, column: str) -> bool:
                r = conn.execute(
                    """
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = %s AND column_name = %s
                    """,
                    (table, column),
                ).fetchone()
                return r is not None

            def _constraint_exists(table: str, constraint: str) -> bool:
                r = conn.execute(
                    """SELECT 1 FROM pg_constraint
                       WHERE conname=%s AND conrelid=%s::regclass""",
                    (constraint, f"public.{table}"),
                ).fetchone()
                return r is not None

            # Enforce tenant ownership at the relational layer as well as in
            # repository predicates. This prevents future code paths from
            # linking a tenant's row to another tenant's parent by ID alone.
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_customer_sources_tenant_source ON customer_knowledge_sources(tenant_id,source_id)")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_customer_uploads_tenant_tender ON customer_tender_uploads(tenant_id,tender_id)")
            tenant_constraints = (
                ("customer_api_keys", "fk_customer_keys_tenant_membership",
                 "FOREIGN KEY (tenant_id,user_id) REFERENCES customer_memberships(tenant_id,user_id) ON DELETE CASCADE"),
                ("customer_knowledge_items", "fk_customer_items_tenant_source",
                 "FOREIGN KEY (tenant_id,source_id) REFERENCES customer_knowledge_sources(tenant_id,source_id) ON DELETE CASCADE"),
                ("customer_tender_uploads", "fk_customer_uploads_tenant_dossier",
                 "FOREIGN KEY (tenant_id,dossier_id) REFERENCES customer_dossiers(tenant_id,dossier_id) ON DELETE CASCADE"),
                ("customer_dossier_line_corrections", "fk_customer_corrections_tenant_dossier",
                 "FOREIGN KEY (tenant_id,dossier_id) REFERENCES customer_dossiers(tenant_id,dossier_id) ON DELETE CASCADE"),
                ("customer_dossier_line_corrections", "fk_customer_corrections_tenant_upload",
                 "FOREIGN KEY (tenant_id,tender_id) REFERENCES customer_tender_uploads(tenant_id,tender_id) ON DELETE CASCADE"),
            )
            for table, constraint, definition in tenant_constraints:
                if not _constraint_exists(table, constraint):
                    conn.execute(f"ALTER TABLE {table} ADD CONSTRAINT {constraint} {definition}")

            if not _col_exists("database_imports", "payload_json"):
                conn.execute("ALTER TABLE database_imports ADD COLUMN payload_json JSONB")

            if not _col_exists("devises", "currency_code"):
                conn.execute("ALTER TABLE devises ADD COLUMN currency_code TEXT")
            for column, ddl in {
                "source_url": "ALTER TABLE devises ADD COLUMN source_url TEXT",
                "validity_date": "ALTER TABLE devises ADD COLUMN validity_date TEXT",
                "tax_basis": "ALTER TABLE devises ADD COLUMN tax_basis TEXT",
                "pricing_scope": "ALTER TABLE devises ADD COLUMN pricing_scope TEXT",
                "pricing_kind": "ALTER TABLE devises ADD COLUMN pricing_kind TEXT",
                "pricing_approved": "ALTER TABLE devises ADD COLUMN pricing_approved BOOLEAN NOT NULL DEFAULT FALSE",
                "pricing_approved_by": "ALTER TABLE devises ADD COLUMN pricing_approved_by TEXT",
                "pricing_approved_at": "ALTER TABLE devises ADD COLUMN pricing_approved_at TEXT",
                "pricing_approval_note": "ALTER TABLE devises ADD COLUMN pricing_approval_note TEXT",
            }.items():
                if not _col_exists("devises", column):
                    conn.execute(ddl)

            if not _col_exists("fournisseurs", "ref_fournisseur"):
                conn.execute("ALTER TABLE fournisseurs ADD COLUMN ref_fournisseur TEXT")

            if not _col_exists("fournisseurs", "commerciaux"):
                conn.execute("ALTER TABLE fournisseurs ADD COLUMN commerciaux TEXT")

            if not _col_exists("files", "detail_status"):
                conn.execute("ALTER TABLE files ADD COLUMN detail_status TEXT")

            if not _col_exists("line_items", "has_price_anomaly"):
                conn.execute("ALTER TABLE line_items ADD COLUMN has_price_anomaly BOOLEAN DEFAULT FALSE")
            for column, ddl in {
                "raw_extracted_total": "ALTER TABLE line_items ADD COLUMN raw_extracted_total NUMERIC(18,2)",
                "price_flag": "ALTER TABLE line_items ADD COLUMN price_flag TEXT",
                "price_note": "ALTER TABLE line_items ADD COLUMN price_note TEXT",
                "math_note": "ALTER TABLE line_items ADD COLUMN math_note TEXT",
                "name_flag": "ALTER TABLE line_items ADD COLUMN name_flag TEXT",
                "name_note": "ALTER TABLE line_items ADD COLUMN name_note TEXT",
            }.items():
                if not _col_exists("line_items", column):
                    conn.execute(ddl)
            for column, ddl in {
                "review_status": "ALTER TABLE line_items ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending'",
                "value_state": "ALTER TABLE line_items ADD COLUMN value_state TEXT NOT NULL DEFAULT 'extracted'",
                "reviewed_by": "ALTER TABLE line_items ADD COLUMN reviewed_by TEXT",
                "reviewed_at": "ALTER TABLE line_items ADD COLUMN reviewed_at TIMESTAMP",
                "is_manual": "ALTER TABLE line_items ADD COLUMN is_manual BOOLEAN NOT NULL DEFAULT FALSE",
                "selected_product_id": "ALTER TABLE line_items ADD COLUMN selected_product_id TEXT",
                "selected_supplier_id": "ALTER TABLE line_items ADD COLUMN selected_supplier_id TEXT",
                "price_source": "ALTER TABLE line_items ADD COLUMN price_source TEXT",
                "price_provenance": "ALTER TABLE line_items ADD COLUMN price_provenance TEXT",
            }.items():
                if not _col_exists("line_items", column):
                    conn.execute(ddl)
            if not _col_exists("estimate_lines", "source_url"):
                conn.execute("ALTER TABLE estimate_lines ADD COLUMN source_url TEXT")
            if not _col_exists("estimate_lines", "price_valid_until"):
                conn.execute("ALTER TABLE estimate_lines ADD COLUMN price_valid_until TEXT")
            if not _col_exists("estimate_lines", "price_basis"):
                conn.execute("ALTER TABLE estimate_lines ADD COLUMN price_basis TEXT")
            if not _col_exists("estimate_lines", "pricing_scope"):
                conn.execute("ALTER TABLE estimate_lines ADD COLUMN pricing_scope TEXT")
            if not _col_exists("estimate_lines", "pricing_kind"):
                conn.execute("ALTER TABLE estimate_lines ADD COLUMN pricing_kind TEXT")
            for column, ddl in {
                "source_span_id": "ALTER TABLE estimate_lines ADD COLUMN source_span_id BIGINT",
                "source_sheet": "ALTER TABLE estimate_lines ADD COLUMN source_sheet TEXT",
                "source_cell_range": "ALTER TABLE estimate_lines ADD COLUMN source_cell_range TEXT",
                "source_evidence": "ALTER TABLE estimate_lines ADD COLUMN source_evidence TEXT",
                "cost_breakdown": "ALTER TABLE estimate_lines ADD COLUMN cost_breakdown JSONB",
            }.items():
                if not _col_exists("estimate_lines", column):
                    conn.execute(ddl)
        for column, ddl in {
            "source_price_ht": "ALTER TABLE estimate_lines ADD COLUMN source_price_ht NUMERIC(18,4)",
            "source_price_unit": "ALTER TABLE estimate_lines ADD COLUMN source_price_unit TEXT",
            "conversion_factor": "ALTER TABLE estimate_lines ADD COLUMN conversion_factor NUMERIC(18,8)",
            "conversion_note": "ALTER TABLE estimate_lines ADD COLUMN conversion_note TEXT",
        }.items():
            if not _col_exists("estimate_lines", column):
                conn.execute(ddl)
            if not _col_exists("estimate_lines", "source_page"):
                conn.execute("ALTER TABLE estimate_lines ADD COLUMN source_page INT")
            if not _col_exists("estimate_lines", "source_row"):
                conn.execute("ALTER TABLE estimate_lines ADD COLUMN source_row INT")
            if not _col_exists("estimate_lines", "candidate_alternatives"):
                conn.execute("ALTER TABLE estimate_lines ADD COLUMN candidate_alternatives JSONB")
            for column, ddl in {
                "review_status": "ALTER TABLE estimate_lines ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending'",
                "reviewed_by": "ALTER TABLE estimate_lines ADD COLUMN reviewed_by TEXT",
                "reviewed_at": "ALTER TABLE estimate_lines ADD COLUMN reviewed_at TIMESTAMP",
                "review_note": "ALTER TABLE estimate_lines ADD COLUMN review_note TEXT",
            }.items():
                if not _col_exists("estimate_lines", column):
                    conn.execute(ddl)
            for column, ddl in {
                "supplier_flag": "ALTER TABLE documents ADD COLUMN supplier_flag TEXT",
                "supplier_note": "ALTER TABLE documents ADD COLUMN supplier_note TEXT",
                "total_flag": "ALTER TABLE documents ADD COLUMN total_flag TEXT",
                "total_note": "ALTER TABLE documents ADD COLUMN total_note TEXT",
                "duplicate_flag": "ALTER TABLE documents ADD COLUMN duplicate_flag TEXT",
                "duplicate_note": "ALTER TABLE documents ADD COLUMN duplicate_note TEXT",
                "date_flag": "ALTER TABLE documents ADD COLUMN date_flag TEXT",
                "date_note": "ALTER TABLE documents ADD COLUMN date_note TEXT",
            }.items():
                if not _col_exists("documents", column):
                    conn.execute(ddl)
            for column, ddl in {
                "data_flag": "ALTER TABLE fournisseurs ADD COLUMN data_flag TEXT",
                "data_note": "ALTER TABLE fournisseurs ADD COLUMN data_note TEXT",
            }.items():
                if not _col_exists("fournisseurs", column):
                    conn.execute(ddl)
            conn.execute(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint WHERE conname = 'chk_total_matches'
                    ) THEN
                        ALTER TABLE line_items
                        ADD CONSTRAINT chk_total_matches
                        CHECK (
                            quantity IS NULL
                            OR unit_price_ht IS NULL
                            OR line_total_ht IS NULL
                            OR abs(line_total_ht - round(quantity * unit_price_ht, 2)) < 0.03
                        ) NOT VALID;
                    END IF;
                END $$;
                """
            )

            conn.commit()
    except Exception as e:
        # Ignore UniqueViolation that happens when two connections try to CREATE TABLE IF NOT EXISTS at once
        if "UniqueViolation" in str(e) or "already exists" in str(e):
            return
        raise
