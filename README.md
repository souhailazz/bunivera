<div align="center">

# Bunivera

### Private tender intelligence for construction teams

<a href="https://readme-typing-svg.demolab.com/?font=Inter&weight=600&size=20&pause=1100&color=176B5B&center=true&vCenter=true&width=760&lines=Turn+tender+dossiers+into+traceable+estimates;Connect+requirements+to+your+own+supplier+knowledge;Keep+your+commercial+data+under+your+control">
  <img src="https://readme-typing-svg.demolab.com/?font=Inter&weight=600&size=20&pause=1100&color=176B5B&center=true&vCenter=true&width=760&lines=Turn+tender+dossiers+into+traceable+estimates;Connect+requirements+to+your+own+supplier+knowledge;Keep+your+commercial+data+under+your+control" alt="Animated tagline: Turn tender dossiers into traceable estimates; connect requirements to your own supplier knowledge; keep commercial data under your control" />
</a>

<br />

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-176B5B.svg)](LICENSE)
![Status: Early development](https://img.shields.io/badge/status-early%20development-d99a2b)
![Local-first](https://img.shields.io/badge/approach-local--first-315a83)

**Bunivera helps construction estimators move from a tender dossier to a reviewed, evidence-linked preliminary estimate.**

[Why Bunivera](#why-bunivera) · [How it works](#how-it-works) · [Architecture](#architecture) · [Run locally](#run-locally) · [Roadmap](#roadmap) · [Contributing](#contributing)

</div>

---

> **Project status:** Bunivera is under active development and is not yet a production-ready estimating system. Extraction, matching, pricing coverage, security, and workflow quality still need validation with authorized customer data and professional estimators. This repository makes no claim of human-verified accuracy or commercial readiness.

## Why Bunivera

Construction tender work is spread across documents and company knowledge. An estimator may need to read the *Règlement de Consultation* (RC), *Cahier des Prescriptions Spéciales* (CPS), *Cahier des Clauses Techniques Particulières* (CCTP), technical schedules, and *Bordereau des Prix* (BPU) or *Décomposition du Prix Global et Forfaitaire* (DPGF). Requirements, quantities, units, product specifications, supplier quotes, and historical prices rarely arrive in one consistent format.

Bunivera is being built to connect those pieces into one traceable workflow:

**Dossier → requirements and BOQ → evidence → company knowledge → compatible matches → preliminary costing → export**

It is a customer-knowledge product, not a universal price book or supplier marketplace. Each company should bring the supplier catalogues, negotiated prices, quotations, purchasing history, labor rates, and installation knowledge it is authorized to use. Bunivera should make gaps visible instead of inventing a product or price.

### Product principles

- **Customer-owned knowledge:** match against the tenant's authorized catalogues and commercial history.
- **Evidence before confidence:** keep the source document and page behind extracted requirements and prices wherever supported.
- **No invented commercial facts:** missing prices and uncertain matches remain unresolved and visible.
- **Local-first operation:** support processing in a customer-controlled environment with local models such as Ollama; optional external AI providers must be deliberately configured.
- **Estimator remains in control:** automate repeatable work and surface exceptions for professional review.
- **Tenant isolation:** one customer's files, products, and prices must not leak into another customer's workspace.

## How it works

```mermaid
flowchart LR
    A[RC · CPS · CCTP · DPGF · BPU] --> B[Upload and classify dossier]
    B --> C[Extract requirements and BOQ]
    C --> D[Attach source evidence]
    D --> E[Compare documents and flag gaps]
    E --> F[Search the customer's knowledge]
    F --> G[Rank technically compatible products]
    G --> H[Apply authorized prices and cost inputs]
    H --> I[Preliminary estimate and export]
    J[Estimator corrections] --> E
    J --> F
    J --> H
```

The intended workflow is:

1. **Bring in a tender dossier.** Upload the tender's PDF and spreadsheet files and organize them as one project.
2. **Extract the structure.** Identify requirements, BOQ rows, quantities, units, specifications, and document relationships.
3. **Keep the evidence.** Link extracted values to their originating file and page or sheet when available; surface missing or conflicting information.
4. **Use the company's knowledge.** Search its own supplier products, technical attributes, negotiated prices, historical quotations, and work rates.
5. **Prepare a preliminary estimate.** Calculate only from known quantities and authorized price inputs. Mark unmatched and unpriced items clearly.
6. **Export for professional review.** Provide structured results that an estimator can inspect, correct, and continue working with.

## What is in this repository

| Component | Purpose |
| --- | --- |
| `backend/` | Dossier intake API and asynchronous processing worker. |
| `frontend_web/` | Next.js dossier and project workspace. |
| `estimation_engine/backend/` | Extraction, supplier matching, customer knowledge, pricing, estimation APIs, and workers. |
| `estimation_engine/frontend/` | Estimation and customer knowledge interface. |
| `excel extract/` | Python library for extracting BPU/DPGF-style spreadsheet rows. |
| `streamlit_dossier_app/` | Local document workbench and supporting pipeline. |
| `docker/`, `docker-compose.yml` | Local multi-service environment. |

These components exist in the codebase, but their presence does not mean every path is complete or production validated. See [Current status](#current-status) and the component READMEs for the state and setup of individual areas.

## Architecture

```mermaid
flowchart TB
    UI[Next.js workspace] --> INTAKE[Dossier API]
    UI --> EST[Estimation API]
    INTAKE --> Q1[(Redis queue)]
    Q1 --> W1[Intake worker]
    EST --> DB[(PostgreSQL)]
    EST --> Q2[(Redis queue)]
    Q2 --> W2[Estimation worker]
    W1 --> STORE[(Persistent document storage)]
    W2 --> STORE
    W2 --> AI[Configured model provider]
    AI --> LOCAL[Ollama / local models]
    AI -. optional, if configured .-> EXT[External provider]
    W2 --> KB[Customer catalogues and price knowledge]
```

The repository uses Python/FastAPI workers, PostgreSQL, Redis, a Next.js frontend, and a separate spreadsheet extraction package. Compose also defines local document storage and model-backed processing. Exact dependency versions and optional provider configuration live in each component's dependency and environment files.

### Local-first does not mean every setting is automatically private

The intended deployment keeps documents and customer knowledge in an environment controlled by the customer and supports local model serving. Optional provider credentials can route configured model tasks to external services. Review provider settings, network access, telemetry, and each model's license before using Bunivera with sensitive or commercial documents. Never upload documents you are not authorized to process.

## Run locally

### Prerequisites

- Git and Docker Compose v2.
- A supported Python and Node.js version for component-level development; check the relevant component manifests.
- For the full Compose worker configuration, a working NVIDIA Container Toolkit/runtime and compatible GPU are currently expected. The worker Compose service requests GPU access and configures CUDA OCR. GPU-free deployments need a deliberately adapted, validated configuration.

### Start the full local stack

1. Clone the repository and enter its root directory.
2. Copy `.env.example` to `.env`.
3. Replace the example PostgreSQL password with a unique value. Keep `DATABASE_URL` consistent with the configured database name, user, password, and Compose hostname. URL-encode special characters in the URL password.
4. Add provider credentials only if you intentionally use those providers. For a customer-specific supplier/client exclusion list, set `CUSTOMER_IDENTITY_MARKERS` to comma-separated names, domains, or contact markers in the private `.env` file.
5. Validate and start:

   ```powershell
   docker compose config -q
   docker compose up --build
   ```

The root Compose file binds its web applications and APIs to loopback. The primary web workspace is exposed at `http://127.0.0.1:38501`; the estimation workspace is at `http://127.0.0.1:38502`; the document workbench is at `http://127.0.0.1:38503`. API health endpoints are available on the locally mapped ports in `docker-compose.yml`.

To stop the stack, use `Ctrl+C` in the Compose session or run `docker compose down`. Persistent named volumes are retained by default. Do not run `docker compose down -v` unless you intend to erase local database, document, and model state.

### Local model setup

The estimation service can use Ollama when configured. Model names and defaults are in `.env.example` and `estimation_engine/docker-compose.yml`. Pulling a model downloads it to the local model service; check its model license and hardware requirements before use. External providers are optional configuration paths and are not required for a local model setup.

### Development setup

Use the package-specific instructions:

- [Estimation engine](estimation_engine/README.md)
- [Dossier intake backend](backend/README.md)
- [Web frontend](frontend_web/README.md)
- [Spreadsheet extractor](excel%20extract/README.md)
- [Streamlit workbench](streamlit_dossier_app/README.md)

## Configuration and data handling

- `.env.example` contains placeholders only. Never commit `.env`, credentials, customer documents, exports, or local model files.
- `CUSTOMER_IDENTITY_MARKERS` is optional and deployment-specific. Keep real customer names/domains private in `.env`; the source and tests use generic example identities.
- Customer price and supplier knowledge must come from data the importing company is authorized to use. Do not treat sample or public web prices as current negotiated pricing.
- Experimental OCR routing flags are disabled in the example configuration. Do not enable them for production based on the existence of the code alone.
- Back up persistent PostgreSQL and document volumes before upgrades or database changes.

## Current status

**Stage: active development / controlled validation.** Core API, frontend, extraction, matching, knowledge import, and estimation components are present, and focused automated tests exist. The end-to-end workflow still needs broader validation with independently reviewed, authorized construction dossiers and customer-owned pricing data.

Known evidence and limits:

- Automated tests show expected code-path behavior, not end-user extraction accuracy.
- OCR engine experiments and artifacts are separate from this public repository's production claim; experimental OCR flags remain off by default.
- No universal price database is included. Company data import and provenance are fundamental to the product.
- No commercial accuracy, time-saved, or production-readiness metric is claimed here.
- Review [PUBLIC_RELEASE_AUDIT.md](PUBLIC_RELEASE_AUDIT.md) for the state of this sanitized source release and its publication checks.

## Roadmap

1. **Trustworthy dossier extraction:** measure requirement and BOQ completeness against independently annotated source documents.
2. **Cross-document intelligence:** connect RC/CPS/CCTP requirements to the right BOQ items and expose contradictions and missing information with citations.
3. **Company knowledge connectors:** make authorized Excel/CSV imports reliable; add carefully scoped Odoo, read-only SQL, and REST connectors with secure credentials and sync logs.
4. **Technically grounded matching:** rank compatible customer products using standards, materials, dimensions, capacities, units, and references; reject incompatible matches with reasons.
5. **Transparent estimation:** calculate from traceable quantities and valid customer prices, keep unknowns unpriced, and export a reviewable preliminary estimate.
6. **Pilot validation:** compare results and human review effort against independent estimator work on representative, authorized dossiers.

## Tests

Run focused tests from the relevant package directory and install that package's development dependencies first. For example, the estimation-engine backend tests are under `estimation_engine/backend/tests/` and use pytest. Frontend checks are declared in `frontend_web/package.json`. Consult component instructions for exact commands and any required environment variables.

Passing tests are not a substitute for source-grounded accuracy review or a real estimator pilot. Do not report unmeasured quality metrics as established results.

## Contributing

Contributions are welcome. Before opening a pull request:

1. Read the component instructions and preserve existing behavior outside your change.
2. Add or update focused tests for the behavior changed.
3. Include source-grounded examples for extraction or matching changes; use synthetic fixtures unless you have permission to redistribute real documents.
4. Never add secrets, customer documents, supplier quotations, proprietary ratebooks, generated model caches, or database exports.
5. Explain known limitations and the evidence behind any performance or accuracy statement.

By submitting a contribution, you agree that it may be distributed under this repository's Apache License 2.0, subject to the applicable contribution and ownership requirements. Do not submit work you are not authorized to license.

## Security and responsible reporting

Do not report customer documents, passwords, API keys, database dumps, or private supplier pricing in public issues. For a suspected security issue, contact the repository maintainer privately through GitHub rather than opening a public exploit report. A dedicated security contact and supported-version policy still need to be established.

## License and third-party software

Bunivera project code in this repository is offered under the **Apache License 2.0**; see [LICENSE](LICENSE). Apache-2.0 allows use, modification, and redistribution subject to its conditions and includes an express patent license. It does not grant rights to Bunivera trademarks, customer data, supplier catalogs, or third-party models.

Dependencies, model weights, fonts, icons, and other bundled works may carry their own terms. Their licenses remain separate and must be checked before redistribution or commercial deployment. The project license does not override a model's restrictions. OCRia is experimental and is not enabled by the default configuration.

---

<div align="center">

**Built for estimators who need evidence, company knowledge, and clear unknowns—not another black box.**

</div>
