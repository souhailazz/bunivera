let API_BASE = normalizeApiBase(
  localStorage.getItem("buniveraApiBase") ||
    "http://127.0.0.1:8001",
);

const els = {
  apiDot: document.getElementById("apiDot"),
  apiStatus: document.getElementById("apiStatus"),
  statDevis: document.getElementById("statDevis"),
  statImports: document.getElementById("statImports"),
  statSucceeded: document.getElementById("statSucceeded"),
  statFailed: document.getElementById("statFailed"),
  qualitySummary: document.getElementById("qualitySummary"),
  qualityAuditPanel: document.getElementById("qualityAuditPanel"),
  qualityAudit: document.getElementById("qualityAudit"),
  refreshQuality: document.getElementById("refreshQuality"),
  uploadForm: document.getElementById("uploadForm"),
  uploadButton: document.getElementById("uploadButton"),
  fileInput: document.getElementById("fileInput"),
  dropZone: document.getElementById("dropZone"),
  selectedFiles: document.getElementById("selectedFiles"),
  uploadProject: document.getElementById("uploadProject"),
  uploadSourceUrl: document.getElementById("uploadSourceUrl"),
  uploadPricingScope: document.getElementById("uploadPricingScope"),
  uploadPricingKind: document.getElementById("uploadPricingKind"),
  uploadLog: document.getElementById("uploadLog"),
  importsList: document.getElementById("importsList"),
  ratebookList: document.getElementById("ratebookList"),
  devisList: document.getElementById("devisList"),
  linesTitle: document.getElementById("linesTitle"),
  linesSubtitle: document.getElementById("linesSubtitle"),
  linesList: document.getElementById("linesList"),
  fullDbList: document.getElementById("fullDbList"),
  dbSearch: document.getElementById("dbSearch"),
  refreshAll: document.getElementById("refreshAll"),
  projectFilter: document.getElementById("projectFilter"),
  anomalyFilter: document.getElementById("anomalyFilter"),
  projectSummary: document.getElementById("projectSummary"),
  estimatePanel: document.getElementById("estimatePanel"),
  exportEstimate: document.getElementById("exportEstimate"),
  generateEstimate: document.getElementById("generateEstimate"),
  estimateCurrency: document.getElementById("estimateCurrency"),
  estimateLabor: document.getElementById("estimateLabor"),
  estimateTransport: document.getElementById("estimateTransport"),
  estimateOverhead: document.getElementById("estimateOverhead"),
  estimateMargin: document.getElementById("estimateMargin"),
  estimateStatus: document.getElementById("estimateStatus"),
  estimateSummary: document.getElementById("estimateSummary"),
  estimateWarnings: document.getElementById("estimateWarnings"),
  pricingGap: document.getElementById("pricingGap"),
  requirementReview: document.getElementById("requirementReview"),
  estimateLines: document.getElementById("estimateLines"),
  projName: document.getElementById("projName"),
  projTotal: document.getElementById("projTotal"),
  projSuppliers: document.getElementById("projSuppliers"),
  projMathErrors: document.getElementById("projMathErrors"),
  projAnomalies: document.getElementById("projAnomalies"),
  priceTrends: document.getElementById("priceTrends"),
  topDeals: document.getElementById("topDeals"),
  compareModal: document.getElementById("compareModal"),
  compareContent: document.getElementById("compareContent"),
  closeModal: document.getElementById("closeModal"),
  apiBaseInput: document.getElementById("apiBaseInput"),
  saveApiBase: document.getElementById("saveApiBase"),
  fournisseursList: document.getElementById("fournisseursList"),
  fournisseurSearch: document.getElementById("fournisseurSearch"),
  fournisseurModal: document.getElementById("fournisseurModal"),
  fprofileName: document.getElementById("fprofileName"),
  fprofileRef: document.getElementById("fprofileRef"),
  fprofileSidebar: document.getElementById("fprofileSidebar"),
  fproductCount: document.getElementById("fproductCount"),
  fproductSearch: document.getElementById("fproductSearch"),
  fproductList: document.getElementById("fproductList"),
  closeFournisseurModal: document.getElementById("closeFournisseurModal"),
};

let selectedDocumentId = null;

if (els.apiBaseInput) {
  els.apiBaseInput.value = API_BASE;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function money(value) {
  if (value === null || value === undefined || value === "") return "-";
  return new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 2 }).format(Number(value));
}

function count(value) {
  if (value === null || value === undefined || value === "") return "0";
  return new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 0 }).format(Number(value));
}

function shortDate(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("fr-FR", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

async function api(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, options);
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json();
}

function normalizeApiBase(value) {
  return String(value || "http://127.0.0.1:8001").trim().replace(/\/+$/, "");
}

function setNotice(text, type = "") {
  els.uploadLog.className = `notice ${type}`.trim();
  els.uploadLog.textContent = text;
}

function setApiStatus(ok, text) {
  els.apiDot.className = `dot ${ok ? "ok" : "bad"}`;
  els.apiStatus.textContent = text;
}

async function checkHealth() {
  try {
    await api("/healthz");
    setApiStatus(true, "API en ligne");
  } catch {
    setApiStatus(false, "API hors ligne");
  }
}

async function loadStats() {
  const data = await api("/api/v1/stats");
  els.statDevis.textContent = data.files ?? 0;
  els.statImports.textContent = data.documents ?? 0;
  els.statSucceeded.textContent = data.line_items ?? 0;
  els.statFailed.textContent = data.imports_failed ?? 0;
}

function statusClass(status) {
  return ["failed", "partial", "pending", "processing", "queued", "skipped"].includes(status) ? status : "";
}

function qualityCount(item, key) {
  return Number(item?.[key] || 0);
}

function qualityBadges(item) {
  const rejected = qualityCount(item, "rejected_specs_count");
  const review = qualityCount(item, "needs_review_specs_count");
  const badges = [];
  if (review > 0) badges.push(`<span class="badge needs-review">${count(review)} à vérifier</span>`);
  if (rejected > 0) badges.push(`<span class="badge rejected">${count(rejected)} rejeté${rejected > 1 ? "s" : ""}</span>`);
  return badges.join(" ");
}

function importWarningText(item) {
  const text = item.error_text || item.detail_status || "";
  if (!text || item.status !== "partial") return text;
  const reasons = text.split(";").map((part) => part.trim()).filter(Boolean);
  if (!reasons.length) return text;
  return `${reasons.length} alerte${reasons.length > 1 ? "s" : ""} : ${reasons.slice(0, 3).join("; ")}`;
}

function documentStatus(item) {
  if (item.ingestion_status === "ocr_needed" || Number(item.has_ocr_flag || 0) > 0) {
    return { label: "OCR requis", className: "pending" };
  }
  if (Number(item.total_ht) > 0) {
    return { label: `${money(item.total_ht)} HT`, className: "" };
  }
  if (Number(item.attribute_count || 0) > 0) {
    return { label: `${count(item.attribute_count)} specs`, className: "info" };
  }
  return { label: "Sans prix", className: "" };
}

function joinBits(values) {
  return values.filter(Boolean).join(" · ");
}

function renderImports(items) {
  if (!items.length) {
    els.importsList.innerHTML = `<div class="empty">Aucun import pour le moment.</div>`;
    return;
  }

  els.importsList.innerHTML = items
    .map((item) => {
      const status = item.status || "-";
      const rows = item.rows_imported ?? 0;
      const warningText = importWarningText(item);
      const detail = item.detail_status && item.status !== "partial" ? `<div class="row-detail">${escapeHtml(item.detail_status)}</div>` : "";
      return `
        <div class="card-row">
          <div class="row-top">
            <span>${escapeHtml(item.file_name)}</span>
            <span class="badge ${statusClass(status)}">${escapeHtml(status)}</span>
          </div>
          ${detail}
          <div class="row-meta">${rows} ligne${Number(rows) > 1 ? "s" : ""} · ${shortDate(item.created_at)}</div>
          ${warningText ? `<div class="row-meta ${status === "partial" ? "warning" : "error"}">${escapeHtml(warningText)}</div>` : ""}
        </div>
      `;
    })
    .join("");
}

function renderDocuments(items) {
  if (!items.length) {
    els.devisList.innerHTML = `<div class="empty">Aucun document extrait.</div>`;
    return;
  }

  els.devisList.innerHTML = items
    .map((item) => {
      const title = item.project_name || item.original_filename || "Document sans titre";
      const selected = String(item.document_id) === String(selectedDocumentId);
      const status = documentStatus(item);
      const metaTop = joinBits([
        item.document_type || "-",
        item.reference_code ? `Ref ${item.reference_code}` : "",
        item.supplier_name || item.client_name || item.primary_brand || "",
      ]);
      const metaBottom = joinBits([
        `${count(item.line_count)} ligne${Number(item.line_count || 0) > 1 ? "s" : ""}`,
        Number(item.priced_line_count || 0) > 0 ? `${count(item.priced_line_count)} avec prix` : "",
        Number(item.attribute_count || 0) > 0 ? `${count(item.attribute_count)} specs` : "",
        qualityCount(item, "needs_review_specs_count") > 0 ? `${count(item.needs_review_specs_count)} à vérifier` : "",
        qualityCount(item, "rejected_specs_count") > 0 ? `${count(item.rejected_specs_count)} rejeté${Number(item.rejected_specs_count) > 1 ? "s" : ""}` : "",
      ]);
      const auditBadges = qualityBadges(item);
      return `
        <button class="card-row clickable ${selected ? "selected" : ""}" data-document-id="${escapeHtml(item.document_id)}" data-title="${escapeHtml(title)}" type="button">
          <div class="row-top">
            <span>${escapeHtml(title)}</span>
            <span class="badge ${status.className}">${escapeHtml(status.label)}</span>
          </div>
          <div class="row-meta">${escapeHtml(metaTop || "-")}</div>
          <div class="row-meta">${escapeHtml(metaBottom || "0 ligne")}</div>
          ${auditBadges ? `<div class="quality-badges">${auditBadges}</div>` : ""}
        </button>
      `;
    })
    .join("");

  for (const node of els.devisList.querySelectorAll("[data-document-id]")) {
    node.addEventListener("click", () => {
      loadLines(node.dataset.documentId, node.dataset.title);
      loadDocumentAudit(node.dataset.documentId, node.dataset.title).catch(() => {});
    });
  }
}

async function loadImports() {
  const data = await api("/api/v1/imports?limit=20");
  renderImports(data.items || []);
}

function renderRatebooks(items) {
  if (!els.ratebookList) return;
  if (!items.length) {
    els.ratebookList.innerHTML = `<div class="empty">Aucune source de prix importée.</div>`;
    return;
  }

  els.ratebookList.innerHTML = items.map((item) => {
    const approved = Boolean(item.pricing_approved);
    const positive = Number(item.positive_price_count || 0);
    const status = approved ? "Approuvé pour le matching" : positive > 0 ? "Validation requise" : "Aucun prix positif";
    const badgeClass = approved ? "ok" : positive > 0 ? "needs-review" : "skipped";
    const action = !approved && positive > 0
      ? `<button class="soft compact approve-ratebook" type="button" data-devise-id="${escapeHtml(item.id)}">Approuver pour le ratebook</button>`
      : "";
    const provenance = approved
      ? `Approuvé par ${item.pricing_approved_by || "réviseur"}${item.pricing_approved_at ? ` · ${shortDate(item.pricing_approved_at)}` : ""}`
      : "Non utilisé automatiquement";
    const validity = item.validity_date
      ? `Valide jusqu'au ${escapeHtml(item.validity_date)}`
      : "Validité non renseignée";
    return `
      <div class="card-row">
        <div class="row-top">
          <span>${escapeHtml(item.intitule || item.source_file || "Devis sans titre")}</span>
          <span class="badge ${badgeClass}">${escapeHtml(status)}</span>
        </div>
        <div class="row-meta">${escapeHtml(item.source_file || "Source inconnue")} · ${count(item.line_count)} lignes · ${count(positive)} avec prix positif · ${escapeHtml(item.currency_code || "Devise inconnue")}</div>
        <div class="row-meta">${escapeHtml(item.pricing_scope || "Périmètre non défini")} · ${escapeHtml(item.pricing_kind || "Nature non définie")}</div>
        <div class="row-meta">${escapeHtml(provenance)} · ${escapeHtml(item.tax_basis || "Base fiscale non renseignée")} · ${validity}</div>
        ${item.pricing_approval_note ? `<div class="row-detail">${escapeHtml(item.pricing_approval_note)}</div>` : ""}
        ${action ? `<div class="ratebook-actions">${action}</div>` : ""}
      </div>
    `;
  }).join("");

  els.ratebookList.querySelectorAll(".approve-ratebook").forEach((button) => {
    button.addEventListener("click", () => approveRatebook(button.dataset.deviseId));
  });
}

async function loadRatebooks() {
  const data = await api("/api/v1/devis?limit=200");
  renderRatebooks(data.items || []);
}

async function approveRatebook(deviseId) {
  const reviewerId = window.prompt("Identifiant du réviseur", "estimator");
  if (!reviewerId) return;
  const reason = window.prompt("Pourquoi cette source peut-elle servir de ratebook ?", "");
  if (!reason) return;
  const taxBasis = (window.prompt("Base fiscale (seul HT est accepté pour le costing)", "HT") || "").trim().toUpperCase();
  if (taxBasis !== "HT") {
    setNotice("Approbation refusée : seule une base HT peut entrer dans le ratebook.", "bad");
    return;
  }
  const validUntil = (window.prompt("Date de validité YYYY-MM-DD (laisser vide si inconnue)", "") || "").trim();
  if (validUntil && !/^\d{4}-\d{2}-\d{2}$/.test(validUntil)) {
    setNotice("Format de validité invalide. Utilisez YYYY-MM-DD.", "bad");
    return;
  }
  const pricingScope = (window.prompt("Périmètre (historical_quote_ratebook ou construction_work_ratebook)", "historical_quote_ratebook") || "").trim().toLowerCase();
  if (!["historical_quote_ratebook", "construction_work_ratebook"].includes(pricingScope)) {
    setNotice("Périmètre de prix invalide.", "bad");
    return;
  }
  const defaultKind = pricingScope === "construction_work_ratebook" ? "installed_work" : "historical_estimate";
  const pricingKind = (window.prompt("Nature (historical_estimate, installed_work ou labor)", defaultKind) || "").trim().toLowerCase();
  if (!["historical_estimate", "installed_work", "labor"].includes(pricingKind)) {
    setNotice("Nature de prix invalide.", "bad");
    return;
  }
  if ((pricingScope === "historical_quote_ratebook" && pricingKind !== "historical_estimate") ||
      (pricingScope === "construction_work_ratebook" && !["installed_work", "labor"].includes(pricingKind))) {
    setNotice("La nature ne correspond pas au périmètre choisi.", "bad");
    return;
  }
  try {
    await api(`/api/v1/devis/${encodeURIComponent(deviseId)}/pricing-approval`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reviewer_id: reviewerId, reason, tax_basis: taxBasis, valid_until: validUntil || null, pricing_scope: pricingScope, pricing_kind: pricingKind }),
    });
    setNotice("Source approuvée pour le ratebook. Les prochaines estimations pourront la consulter.", "good");
    await loadRatebooks();
  } catch (error) {
    setNotice(`Approbation refusée : ${error.message}`, "bad");
  }
}

async function loadDocuments() {
  const data = await api("/api/v1/documents?limit=30");
  renderDocuments(data.items || []);
}

function renderQualitySummary(data) {
  if (!els.qualitySummary) return;
  const reasons = data.top_rejection_reasons || [];
  const docs = data.documents_with_most_rejected_specs || [];
  const partialImports = data.partial_imports || [];
  els.qualitySummary.innerHTML = `
    <article class="quality-metric">
      <span>Specs valides</span>
      <strong>${count(data.valid_specs_count)}</strong>
    </article>
    <article class="quality-metric">
      <span>À vérifier</span>
      <strong>${count(data.needs_review_specs_count)}</strong>
    </article>
    <article class="quality-metric">
      <span>Specs rejetées</span>
      <strong>${count(data.rejected_specs_count)}</strong>
    </article>
    <article class="quality-metric">
      <span>Imports partiels</span>
      <strong>${count(partialImports.length)}</strong>
    </article>
    <div class="quality-list">
      <strong>Motifs principaux</strong>
      ${reasons.length ? reasons.map((item) => `
        <div class="quality-row">
          <span>${escapeHtml(item.reason || "-")}</span>
          <b>${count(item.count)}</b>
        </div>
      `).join("") : `<div class="empty">Aucune spécification rejetée.</div>`}
    </div>
    <div class="quality-list">
      <strong>Documents avec audit</strong>
      ${docs.length ? docs.map((item) => `
        <button class="quality-row button-row" data-quality-document="${escapeHtml(item.document_id)}" data-quality-title="${escapeHtml(item.title || item.original_filename || "Document")}" type="button">
          <span>${escapeHtml(item.title || item.original_filename || `Document ${item.document_id}`)}</span>
          <b>${count(item.rejected_specs)}</b>
        </button>
      `).join("") : `<div class="empty">Aucun document à revoir.</div>`}
    </div>
  `;
  for (const button of els.qualitySummary.querySelectorAll("[data-quality-document]")) {
    button.addEventListener("click", () => loadDocumentAudit(button.dataset.qualityDocument, button.dataset.qualityTitle));
  }
}

function renderAuditSpecs(specs, rowsNeedingReview, title) {
  if (!els.qualityAudit || !els.qualityAuditPanel) return;
  const auditSpecs = specs.filter((spec) => ["rejected", "needs_review"].includes(spec.validation_status));
  els.qualityAuditPanel.open = true;
  els.qualityAudit.innerHTML = `
    <div class="audit-header">
      <strong>${escapeHtml(title || "Document audit")}</strong>
      <span>${count(auditSpecs.length)} specs auditées · ${count(rowsNeedingReview.length)} lignes signalées</span>
    </div>
    ${auditSpecs.length ? `
      <div class="audit-table table-wrap">
        <table>
          <thead>
            <tr>
              <th>Statut</th>
              <th>Type détecté</th>
              <th>Valeur brute</th>
              <th>Motif</th>
              <th>Source</th>
            </tr>
          </thead>
          <tbody>
            ${auditSpecs.map((spec) => `
              <tr>
                <td><span class="badge ${spec.validation_status === "rejected" ? "rejected" : "needs-review"}">${escapeHtml(spec.validation_status)}</span></td>
                <td>${escapeHtml(spec.spec_type || "-")}</td>
                <td><code>${escapeHtml(spec.raw_match || spec.value_text || "-")}</code></td>
                <td>${escapeHtml(spec.rejection_reason || "à vérifier")}</td>
                <td>${escapeHtml(joinBits([
                  spec.source_page ? `p.${spec.source_page}` : "",
                  spec.source_row ? `row ${spec.source_row}` : "",
                  spec.description_raw || "",
                ]) || "-")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    ` : `<div class="empty">Aucune spécification rejetée ou à vérifier pour ce document.</div>`}
  `;
}

async function loadQualitySummary() {
  if (!els.qualitySummary) return;
  const data = await api("/api/v1/quality/summary");
  renderQualitySummary(data);
}

async function loadDocumentAudit(documentId, title) {
  if (!documentId || !els.qualityAudit) return;
  els.qualityAuditPanel.open = true;
  els.qualityAudit.innerHTML = `<div class="empty">Chargement des enregistrements d'audit...</div>`;
  const data = await api(`/api/v1/quality/documents/${encodeURIComponent(documentId)}`);
  renderAuditSpecs(data.specs || [], data.rows_needing_review || [], title);
}

async function loadLines(documentId, title) {
  selectedDocumentId = documentId;
  els.linesTitle.textContent = title || "Lines";
  els.linesSubtitle.textContent = "Chargement...";
  els.linesList.className = "empty";
  els.linesList.textContent = "Chargement des lignes...";
  renderDocuments((await api("/api/v1/documents?limit=30")).items || []);

  if (!documentId) {
    els.linesList.className = "empty";
    els.linesList.textContent = "Sélectionnez un document pour afficher ses lignes.";
    els.linesSubtitle.textContent = "";
    return;
  }
  const data = await api(`/api/v1/documents/${encodeURIComponent(documentId)}/line-items`);
  const rows = data.items || [];
  const rejectedCount = rows.reduce((sum, row) => sum + qualityCount(row, "rejected_specs_count"), 0);
  const reviewCount = rows.reduce((sum, row) => sum + qualityCount(row, "needs_review_specs_count"), 0);
  els.linesSubtitle.textContent = joinBits([
    `${rows.length} ligne${rows.length > 1 ? "s" : ""}`,
    reviewCount ? `${count(reviewCount)} à vérifier` : "",
    rejectedCount ? `${count(rejectedCount)} rejeté${rejectedCount > 1 ? "s" : ""}` : "",
  ]);

  if (!rows.length) {
    els.linesList.className = "empty";
    els.linesList.textContent = "Aucune ligne trouvée.";
    return;
  }

  els.linesList.className = "table-wrap";
  els.linesList.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Ligne</th>
          <th>Ref Fournisseur</th>
          <th>Désignation</th>
          <th>Marque</th>
          <th>Catégorie</th>
          <th>Qté</th>
          <th>Unité</th>
          <th>PU HT</th>
          <th>Total HT</th>
          <th>Discount %</th>
          <th>TVA %</th>
          <th>Total TTC</th>
          <th>Currency</th>
          <th>Power (kW)</th>
          <th>Dimensions (mm)</th>
          <th>Flow Rate (m3/h)</th>
          <th>Pressure (Pa)</th>
          <th>Doc Total HT</th>
          <th>Confiance</th>
          <th>Alertes parsing</th>
          <th>Audit specs</th>
        </tr>
      </thead>
      <tbody>
        ${rows
          .map(
            (line) => `
              <tr>
                <td>${escapeHtml(line.line_number)}</td>
                <td>${escapeHtml(line.ref_fournisseur || "-")}</td>
                <td>${escapeHtml(line.designation || "-")}</td>
                <td>${escapeHtml(line.brand || "-")}</td>
                <td>${escapeHtml(line.category || "-")}</td>
                <td class="num">${money(line.qty)}</td>
                <td>${escapeHtml(line.unit || "-")}</td>
                <td class="num">${money(line.pu_ht)}</td>
                <td class="num">${money(line.total_ht)}</td>
                <td class="num">${money(line.discount_pct)}</td>
                <td class="num">${money(line.tva_pct)}</td>
                <td class="num">${money(line.total_ttc)}</td>
                <td>${escapeHtml(line.currency || "-")}</td>
                <td>${escapeHtml(line.specs?.power_kw || "-")}</td>
                <td>${escapeHtml(line.specs?.dimensions_mm || "-")}</td>
                <td>${escapeHtml(line.specs?.flow_rate_m3h || "-")}</td>
                <td>${escapeHtml(line.specs?.pressure_pa || "-")}</td>
                <td class="num">${money(line.doc_total_ht)}</td>
                <td>${escapeHtml(line.confidence_score ?? "-")}</td>
                <td>${escapeHtml(line.parse_warnings ?? "-")}</td>
                <td>${qualityBadges(line) || "-"}</td>
              </tr>
            `,
          )
          .join("")}
      </tbody>
    </table>
  `;
}

function renderFullDb(rows) {
  if (!rows.length) {
    els.fullDbList.className = "empty";
    els.fullDbList.textContent = "Aucune ligne en base.";
    return;
  }

  els.fullDbList.className = "table-wrap full-db-table";
  els.fullDbList.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Projet</th>
          <th>File</th>
          <th>Supplier</th>
          <th>Alerts</th>
          <th>Ref</th>
          <th>Item</th>
          <th>Marque</th>
          <th class="num">Qté</th>
          <th class="num">PU HT</th>
          <th class="num">Total</th>
          <th>Technical Specs</th>
        </tr>
      </thead>
      <tbody>
        ${rows
          .map(
            (row) => {
              const alerts = [];
              if (row.has_price_anomaly) alerts.push('<span class="badge rejected" title="Prix supérieur à la moyenne" style="cursor:help">Prix</span>');
              if (row.has_math_error) alerts.push('<span class="badge needs-review" title="Qté x PU différent du total" style="cursor:help">Calcul</span>');
              if (qualityCount(row, "needs_review_specs_count") > 0) {
                alerts.push(`<button class="audit-link" data-audit-doc="${escapeHtml(row.document_id)}" data-audit-title="${escapeHtml(row.project_name || row.original_filename || "Document")}" type="button">${count(row.needs_review_specs_count)} à vérifier</button>`);
              }
              if (qualityCount(row, "rejected_specs_count") > 0) {
                alerts.push(`<button class="audit-link rejected" data-audit-doc="${escapeHtml(row.document_id)}" data-audit-title="${escapeHtml(row.project_name || row.original_filename || "Document")}" type="button">${count(row.rejected_specs_count)} rejeté${Number(row.rejected_specs_count) > 1 ? "s" : ""}</button>`);
              }
              const supplierName = row.effective_supplier_name || row.supplier_name || row.brand || row.manufacturer || row.client_name || "-";
              const supplierCell = row.fournisseur_id && supplierName !== "-"
                ? `<button class="supplier-link" data-full-db-fid="${escapeHtml(row.fournisseur_id)}" type="button">${escapeHtml(supplierName)}</button>`
                : escapeHtml(supplierName);
              
              return `
              <tr class="${row.has_price_anomaly ? 'anomaly-row' : ''}">
                <td><span class="project-tag">${escapeHtml(row.project_name || "Unassigned")}</span></td>
                <td><small>${escapeHtml(row.original_filename)}</small></td>
                <td>${supplierCell}</td>
                <td class="alerts-cell">${alerts.join(" ") || "-"}</td>
                <td><small>${escapeHtml(row.item_ref || row.reference_code || "-")}</small></td>
                <td><strong>${escapeHtml(row.description_raw || row.project_name || "-")}</strong></td>
                <td>${escapeHtml(row.brand || row.manufacturer || "-")}</td>
                <td class="num">${money(row.quantity)}</td>
                <td class="num">${money(row.unit_price_ht)}</td>
                <td class="num">${money(row.line_total_ht || row.total_ht)}</td>
                <td><small>${escapeHtml(row.attributes || "-")}</small></td>
              </tr>
            `;}
          )
          .join("")}
      </tbody>
    </table>
  `;

  for (const button of els.fullDbList.querySelectorAll("[data-full-db-fid]")) {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      openFournisseurProfile(button.dataset.fullDbFid);
    });
  }
  for (const button of els.fullDbList.querySelectorAll("[data-audit-doc]")) {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      loadDocumentAudit(button.dataset.auditDoc, button.dataset.auditTitle).catch(() => {});
    });
  }
}

async function loadProjects() {
  const data = await api("/api/v1/projects");
  const projects = data.items || [];
  const current = els.projectFilter.value;
  els.projectFilter.innerHTML = '<option value="">Tous les projets</option>' + 
    projects.map(p => `<option value="${p.project_id}" ${String(p.project_id) === current ? 'selected' : ''}>${escapeHtml(p.name)}</option>`).join("");
  if (els.uploadProject) {
    const uploadCurrent = els.uploadProject.value;
    els.uploadProject.innerHTML = '<option value="">Nouveau dossier (détecté du fichier)</option>' +
      projects.map(p => `<option value="${p.project_id}" ${String(p.project_id) === uploadCurrent ? 'selected' : ''}>${escapeHtml(p.name)}</option>`).join("");
  }
}

async function loadFullDb() {
  const q = (els.dbSearch.value || "").trim();
  const projectId = els.projectFilter.value;
  const anomalyType = els.anomalyFilter.value;
  
  if (projectId) {
    loadProjectSummary(projectId);
    loadLatestEstimate(projectId).catch(() => renderEstimateEmpty());
    loadAutomation(projectId).catch(() => {});
    loadPricingGap(projectId).catch(() => {});
    els.projectSummary.style.display = 'block';
    if (els.estimatePanel) els.estimatePanel.style.display = 'block';
  } else {
    els.projectSummary.style.display = 'none';
    if (els.estimatePanel) els.estimatePanel.style.display = 'none';
  }

  let url = `/api/v1/full-db?limit=300`;
  if (q) url += `&q=${encodeURIComponent(q)}`;
  if (projectId) url += `&project_id=${projectId}`;
  if (anomalyType) url += `&anomaly_type=${anomalyType}`;
  
  const data = await api(url);
  renderFullDb(data.items || []);
}

async function loadProjectSummary(projectId) {
  const data = await api(`/api/v1/projects/${projectId}/summary`);
  els.projName.textContent = `Dossier : ${data.name}`;
  els.projTotal.textContent = `${money(data.total_ht)} MAD`;
  els.projSuppliers.textContent = data.supplier_count;
  els.projMathErrors.textContent = data.math_errors;
  els.projAnomalies.textContent = data.price_anomalies;
}

function renderEstimateEmpty(message = "Aucune estimation générée pour ce projet.") {
  if (!els.estimateSummary) return;
  if (els.exportEstimate) {
    els.exportEstimate.hidden = true;
    els.exportEstimate.removeAttribute("href");
  }
  els.estimateStatus.textContent = message;
  els.estimateStatus.className = "notice";
  els.estimateSummary.innerHTML = "";
  els.estimateWarnings.innerHTML = "";
  if (els.pricingGap) els.pricingGap.innerHTML = "";
  els.estimateLines.innerHTML = `<div class="empty">${escapeHtml(message)}</div>`;
}

function renderPricingGap(data) {
  if (!els.pricingGap) return;
  const items = data?.items || [];
  if (!items.length) {
    els.pricingGap.innerHTML = "";
    return;
  }
  const referenceItems = items.filter((item) => (item.reference_candidates || []).length > 0);
  const candidateItems = items.filter((item) => (item.candidate_alternatives || []).length > 0);
  const reasonLabels = {
    no_catalogue_match: "aucun tarif fournisseur compatible",
    no_confident_priced_match: "match tarifé sous le seuil de confiance",
    technical_compatibility_unproven: "compatibilité technique non prouvée",
    pricing_scope_incompatible: "périmètre de prix incompatible",
    price_basis_unverified: "base fiscale ou type de prix non vérifié",
    price_expired: "prix expiré",
    cross_document_conflict_requires_review: "conflit inter-document à revoir",
    missing_or_invalid_quantity: "quantité manquante ou invalide",
  };
  const reasonCounts = items.reduce((counts, item) => {
    const reason = item.reason || "unresolved_without_reason";
    counts[reason] = (counts[reason] || 0) + 1;
    return counts;
  }, {});
  const reasonSummary = Object.entries(reasonCounts)
    .map(([reason, value]) => `${count(value)} · ${escapeHtml(reasonLabels[reason] || reason)}`)
    .join(" · ");
  const visibleItems = items.slice(0, 24);
  const omittedCount = Math.max(0, items.length - visibleItems.length);
  const candidateMarkup = visibleItems.map((item) => {
    const supplierCandidates = (item.candidate_alternatives || []).slice(0, 3);
    const supplierText = supplierCandidates.map((candidate) => {
      const price = candidate.price == null ? "prix non disponible" : `${money(candidate.price)} ${candidate.currency || ""}/${candidate.unit || "u"}`;
      const detailUrl = /^https?:\/\//i.test(String(candidate.source_url || "")) ? String(candidate.source_url) : "";
      const label = `${candidate.designation || candidate.reference || "Candidat fournisseur"} · ${price} · score ${candidate.score == null ? "-" : Number(candidate.score).toFixed(1)} · refusé: ${candidate.rejection_reason || "à revoir"}`;
      const source = [candidate.supplier_name, candidate.price_basis, candidate.source_file].filter(Boolean).join(" · ");
      const content = `${label}${source ? ` · ${source}` : ""}`;
      return detailUrl
        ? `<a href="${escapeHtml(detailUrl)}" target="_blank" rel="noreferrer">${escapeHtml(content)}</a>`
        : escapeHtml(content);
    }).join("<br>");
    const publicCandidates = (item.reference_candidates || []).slice(0, 3);
    const referenceText = publicCandidates.map((candidate) => {
      const range = `${money(candidate.price_ht_min)}–${money(candidate.price_ht_max)} ${candidate.currency || ""}`;
      const detailUrl = /^https?:\/\//i.test(String(candidate.detail_url || "")) ? String(candidate.detail_url) : "";
      const label = `${candidate.name || candidate.reference_code || "Référence"} · médiane ${money(candidate.price_ht_median)} ${candidate.currency || ""}/${candidate.reference_unit || candidate.sales_unit || "u"} · ${range} · ${candidate.evidence_level || "niveau non précisé"}`;
      return detailUrl
        ? `<a href="${escapeHtml(detailUrl)}" target="_blank" rel="noreferrer">${escapeHtml(label)}</a>`
        : escapeHtml(label);
    }).join("<br>");
    const source = [item.source_file, item.source_page ? `p.${item.source_page}` : "", item.source_row ? `ligne ${item.source_row}` : ""]
      .filter(Boolean).join(" · ");
    return `<tr>
      <td><strong>${escapeHtml(item.designation || "-")}</strong><br><small>${escapeHtml(source || "Source non précisée")}</small></td>
      <td class="num">${money(item.quantity)}</td>
      <td>${escapeHtml(item.unit || "-")}</td>
      <td>${supplierText || "-"}</td>
      <td>${referenceText || "-"}</td>
    </tr>`;
  }).join("");
  const unpricedCount = Number(data.unpriced_line_count ?? items.length);
  els.pricingGap.innerHTML = `
    <details class="pricing-gap-panel" open>
      <summary>Gap de prix · ${count(unpricedCount)} ligne${unpricedCount > 1 ? "s" : ""} non tarifée${unpricedCount > 1 ? "s" : ""}</summary>
      <div class="notice warning"><strong>À ne pas confondre avec un prix approuvé :</strong> ${count(candidateItems.length)} ligne${candidateItems.length > 1 ? "s" : ""} ont des candidats fournisseurs refusés et ${count(referenceItems.length)} ligne${referenceItems.length > 1 ? "s" : ""} ont une référence publique comparable. Les deux restent exclus du calcul automatique tant que la preuve n'est pas complète.</div>
      <p class="pricing-gap-meta">${reasonSummary}</p>
      ${items.length ? `<div class="table-wrap"><table><thead><tr><th>Ligne source</th><th class="num">Qté</th><th>Unité</th><th>Candidats fournisseurs · motif de refus</th><th>Référence publique · preuve</th></tr></thead><tbody>${candidateMarkup}</tbody></table></div>${omittedCount ? `<small>${count(omittedCount)} autre${omittedCount > 1 ? "s" : ""} ligne${omittedCount > 1 ? "s" : ""} non affichée${omittedCount > 1 ? "s" : ""} dans cette vue.</small>` : ""}` : `<p class="empty">Aucun écart de prix. Un devis fournisseur ou un tarif de travaux validé reste nécessaire lorsque des lignes sont non tarifées.</p>`}
      <small class="pricing-gap-footnote">Rôle des données : référence publique uniquement · non éligible au pricing automatique · validation technique, unité, zone et date requises.</small>
    </details>`;
}

function renderEstimate(data) {
  const currency = data.currency || data.target_currency || "";
  const autoPriced = Number(data.auto_priced_line_count || 0);
  const reviewedPriced = Number(data.review_approved_line_count || 0);
  const priced = Number(data.priced_line_count ?? autoPriced);
  const eligible = Number(data.eligible_line_count || 0);
  const coverage = Number(data.price_coverage || 0) * 100;
  const automation = eligible ? (autoPriced / eligible) * 100 : 0;
  els.estimateStatus.textContent = `Préliminaire · ${priced}/${eligible} lignes tarifées · automatisation ${automation.toFixed(1)}%`;
  els.estimateStatus.className = `notice ${priced < eligible ? "warning" : "good"}`;
  if (els.exportEstimate) {
    const projectId = data.project_id || els.projectFilter.value;
    els.exportEstimate.href = `${API_BASE}/api/v1/projects/${encodeURIComponent(projectId)}/estimate/latest.xlsx`;
    els.exportEstimate.hidden = false;
  }
  els.estimateSummary.innerHTML = `
    <article><span>Sous-total HT</span><strong>${money(data.subtotal_ht)} ${escapeHtml(currency)}</strong></article>
    <article><span>Coût chargé HT</span><strong>${money(data.total_cost_ht)} ${escapeHtml(currency)}</strong></article>
    <article><span>Total vente HT</span><strong>${money(data.total_sell_ht)} ${escapeHtml(currency)}</strong></article>
    <article><span>Tarifé</span><strong>${coverage.toFixed(1)}%</strong></article>
    <article><span>Revu</span><strong>${reviewedPriced}</strong></article>
  `;
  const warnings = data.warnings || data.warnings_json || [];
  const unpricedReasons = data.unpriced_reason_counts || {};
  const reasonLabels = {
    no_catalogue_match: "aucun produit ou tarif compatible trouvé",
    no_confident_priced_match: "match tarifé sous le seuil de confiance",
    technical_compatibility_unproven: "compatibilité technique non prouvée",
    pricing_scope_incompatible: "source de prix d’un périmètre incompatible",
    price_basis_unverified: "base fiscale ou type de prix non vérifié",
    price_expired: "prix expiré",
    cross_document_conflict_requires_review: "conflit inter-document à revoir",
    unresolved_without_reason: "raison non renseignée",
  };
  const reasonSummary = Object.entries(unpricedReasons)
    .map(([reason, count]) => `${count} · ${reasonLabels[reason] || reason}`)
    .join(" · ");
  els.estimateWarnings.innerHTML = [
    ...warnings.map((warning) => `<div class="notice warning">${escapeHtml(warning)}</div>`),
    reasonSummary ? `<div class="notice warning"><strong>Lignes non tarifées :</strong> ${escapeHtml(reasonSummary)}</div>` : "",
  ].join("");
  const rows = data.lines || [];
  if (!rows.length) {
    els.estimateLines.innerHTML = `<div class="empty">Aucune ligne éligible.</div>`;
    return;
  }
  els.estimateLines.innerHTML = `
    <table>
      <thead><tr><th>Désignation</th><th class="num">Qté</th><th>Unité</th><th>Fournisseur</th><th class="num">PU HT</th><th class="num">Total HT</th><th>État / preuve</th></tr></thead>
      <tbody>
        ${rows.map((row) => {
          const status = row.automation_status === "auto_priced" ? "Automatique" : row.automation_status === "review_approved" ? "Approuvé après revue" : "Exception";
          const pricingScope = row.pricing_scope === "construction_work_ratebook"
            ? "Tarif travaux à sourcer"
            : row.pricing_scope === "historical_quote_ratebook"
              ? "Historique de devis"
              : row.pricing_scope === "approved_supplier_selection"
                ? "Choix fournisseur approuvé"
                : "Catalogue fournisseur";
          const pricingKind = row.pricing_kind === "labor"
            ? "Main d'œuvre"
            : row.pricing_kind === "installed_work"
              ? "Ouvrage posé"
              : row.pricing_kind === "historical_estimate"
                ? "Historique"
                : "";
          const rowWarnings = row.warnings || row.warnings_json || [];
          const sourceLocation = row.source_file
            ? `${row.source_file}${row.source_page ? ` · p.${row.source_page}` : ""}${row.source_row ? ` · ligne ${row.source_row}` : ""}`
            : "";
          const sourceCoordinates = [
            row.source_sheet ? `feuille ${row.source_sheet}` : "",
            row.source_cell_range ? `cellules ${row.source_cell_range}` : "",
          ].filter(Boolean).join(" · ");
          const sourceExcerpt = row.source_evidence
            ? ` · « ${String(row.source_evidence).slice(0, 260)}${String(row.source_evidence).length > 260 ? "…" : ""} »`
            : "";
          const conversionEvidence = row.conversion_note
            ? ` · source ${money(row.source_price_ht)} ${row.source_price_unit || ""} → ${row.unit_code || ""} × ${money(row.conversion_factor)}`
            : "";
          const validityEvidence = row.price_valid_until
            ? ` · valable jusqu'au ${row.price_valid_until}`
            : "";
          const evidence = `${sourceLocation || rowWarnings.join(", ") || "À revoir"}${sourceCoordinates ? ` · ${sourceCoordinates}` : ""}${sourceExcerpt}${conversionEvidence}${validityEvidence}`;
          const sourceUrl = /^https?:\/\//i.test(String(row.source_url || "")) ? String(row.source_url) : "";
          const alternatives = row.candidate_alternatives || row.candidate_alternatives_json || [];
          const alternativesMarkup = alternatives.length
            ? `<details><summary>${alternatives.length} alternative${alternatives.length > 1 ? "s" : ""} à vérifier</summary><small>${alternatives.map((candidate) => `<span class="estimate-alternative"><span>${escapeHtml(candidate.designation || candidate.product_id || "Produit")} · ${escapeHtml(candidate.rejection_reason || "à vérifier")}</span><button type="button" class="secondary approve-alternative" data-estimate-line-id="${escapeHtml(row.estimate_line_id)}" data-product-id="${escapeHtml(candidate.product_id || "")}" data-rejection-reason="${escapeHtml(candidate.rejection_reason || "")}">Revoir</button></span>`).join("")}</small></details>`
            : "";
          const evidenceMarkup = sourceUrl
            ? `<a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noreferrer">${escapeHtml(evidence)}</a>`
            : escapeHtml(evidence);
          return `<tr>
            <td><strong>${escapeHtml(row.designation || "-")}</strong></td>
            <td class="num">${money(row.quantity)}</td>
            <td>${escapeHtml(row.unit_code || "-")}</td>
            <td><small>${escapeHtml(row.supplier_id || row.product_id || "-")}</small></td>
            <td class="num">${money(row.unit_price_ht)} ${escapeHtml(row.currency || "")}</td>
            <td class="num">${money(row.line_total_ht)} ${escapeHtml(row.currency || "")}</td>
            <td><span class="badge ${row.automation_status === "auto_priced" ? "ok" : "needs-review"}">${status}</span><br><small>${escapeHtml(pricingScope)}${pricingKind ? ` · ${escapeHtml(pricingKind)}` : ""} · ${evidenceMarkup}</small>${alternativesMarkup}</td>
          </tr>`;
        }).join("")}
      </tbody>
    </table>
  `;
  els.estimateLines.querySelectorAll(".approve-alternative").forEach((button) => {
    button.addEventListener("click", () => approveEstimateAlternative(button.dataset.estimateLineId, button.dataset.productId, button.dataset.rejectionReason));
  });
}

async function approveEstimateAlternative(estimateLineId, productId, rejectionReason) {
  const projectId = els.projectFilter.value;
  const reviewerId = window.prompt("Identifiant du réviseur", "estimator");
  if (!reviewerId) return;
  const requiresConfirmation = rejectionReason === "technical_compatibility_unproven";
  const reason = window.prompt("Motif de la revue (obligatoire pour une exception technique ou un score faible)", "");
  if ((requiresConfirmation || rejectionReason === "below_min_match_score") && !reason) return;
  try {
    const data = await api(`/api/v1/projects/${encodeURIComponent(projectId)}/estimate/latest/lines/${encodeURIComponent(estimateLineId)}/approve-alternative`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ product_id: productId, reviewer_id: reviewerId, reason: reason || null, confirm_technical_compatibility: requiresConfirmation }),
    });
    renderEstimate(data);
  } catch (error) {
    window.alert(`Approbation impossible : ${error.message}`);
  }
}

async function loadLatestEstimate(projectId) {
  const data = await api(`/api/v1/projects/${encodeURIComponent(projectId)}/estimate/latest`);
  renderEstimate(data);
}

async function loadPricingGap(projectId) {
  const data = await api(`/api/v1/projects/${encodeURIComponent(projectId)}/pricing-gap`);
  renderPricingGap(data);
}

async function loadAutomation(projectId) {
  const snapshot = await api(`/api/v1/projects/${encodeURIComponent(projectId)}/automation`);
  const notices = [];
  const missing = snapshot.missing_document_types || [];
  if (missing.length) {
    notices.push(`<div class="notice warning">Documents attendus manquants : ${escapeHtml(missing.join(", "))}</div>`);
  }
  if ((snapshot.conflicts || []).length) {
    notices.push(`<div class="notice warning">${count(snapshot.conflicts.length)} conflit${snapshot.conflicts.length > 1 ? "s" : ""} de quantité/unité entre documents.</div>`);
    const conflictEvidence = snapshot.conflicts.slice(0, 5).map((item) => {
      const values = (item.values || []).map((value) => {
        const location = [value.source_file, value.page ? `p.${value.page}` : "", value.row ? `ligne ${value.row}` : ""].filter(Boolean).join(" · ");
        return `${escapeHtml(location || "source non précisée")} — ${escapeHtml(`${value.quantity ?? "?"} ${value.unit || ""}`.trim())}`;
      }).join(" <br> ");
      return `<li><strong>${escapeHtml(item.normalized_designation || "Ligne")}</strong><br>${values}</li>`;
    }).join("");
    notices.push(`<details class="notice warning"><summary>Voir les sources en conflit</summary><ul>${conflictEvidence}</ul><small>Ces lignes restent non tarifées automatiquement jusqu'à résolution de la quantité/unité.</small></details>`);
  }
  if ((snapshot.duplicates || []).length) {
    notices.push(`<div class="notice warning">${count(snapshot.duplicates.length)} doublon${snapshot.duplicates.length > 1 ? "s" : ""} potentiel${snapshot.duplicates.length > 1 ? "s" : ""} détecté${snapshot.duplicates.length > 1 ? "s" : ""}.</div>`);
  }
  if ((snapshot.requirement_conflicts || []).length) {
    notices.push(`<div class="notice warning">${count(snapshot.requirement_conflicts.length)} conflit${snapshot.requirement_conflicts.length > 1 ? "s" : ""} de quantité/unité dans les exigences.</div>`);
    const requirementConflictEvidence = snapshot.requirement_conflicts.slice(0, 5).map((item) => {
      const values = (item.values || []).map((value) => {
        const source = value.source || {};
        const location = [source.source_file || value.source_file, source.page ? `p.${source.page}` : "", source.row ? `ligne ${source.row}` : ""].filter(Boolean).join(" · ");
        return `${escapeHtml(location || "source non précisée")} — ${escapeHtml(`${value.quantity ?? "?"} ${value.unit || ""}`.trim())}`;
      }).join(" <br> ");
      return `<li><strong>${escapeHtml(item.normalized_designation || "Exigence")}</strong><br>${values}</li>`;
    }).join("");
    notices.push(`<details class="notice warning"><summary>Voir les preuves des exigences en conflit</summary><ul>${requirementConflictEvidence}</ul></details>`);
  }
  if ((snapshot.requirement_duplicates || []).length) {
    notices.push(`<div class="notice warning">${count(snapshot.requirement_duplicates.length)} exigence${snapshot.requirement_duplicates.length > 1 ? "s" : ""} répétée${snapshot.requirement_duplicates.length > 1 ? "s" : ""} entre sources.</div>`);
  }
  const narrativeRequirements = (snapshot.requirements || []).filter((item) => item.metadata && item.metadata.source === "narrative_text");
  if (narrativeRequirements.length) {
    const evidence = narrativeRequirements.slice(0, 5).map((item) => {
      const metadata = item.metadata || {};
      const page = metadata.source_page ? `p. ${metadata.source_page}` : "page non précisée";
      return `<li>${escapeHtml(page)} — ${escapeHtml(metadata.evidence_text || item.designation || "Exigence narrative")}</li>`;
    }).join("");
    notices.push(`<details class="notice warning"><summary>${count(narrativeRequirements.length)} exigence${narrativeRequirements.length > 1 ? "s" : ""} narrative${narrativeRequirements.length > 1 ? "s" : ""} à revoir</summary><ul>${evidence}</ul><small>Ces éléments sont liés à leur page source et restent exclus du matching/pricing automatique.</small></details>`);
  }
  if (notices.length) {
    els.estimateWarnings.insertAdjacentHTML("afterbegin", notices.join(""));
  }
  renderRequirementReview(snapshot.requirements || []);
}

function requirementStatusLabel(status) {
  return {
    pending: "À revoir",
    needs_correction: "Correction enregistrée",
    approved: "Approuvée",
    rejected: "Rejetée",
  }[status] || "À revoir";
}

function renderRequirementReview(requirements) {
  if (!els.requirementReview) return;
  if (!requirements.length) {
    els.requirementReview.innerHTML = "";
    return;
  }
  const rows = requirements.map((item) => {
    const metadata = item.metadata || {};
    const status = metadata.review_status || "pending";
    const page = metadata.source_page || metadata.page_no || "";
    const sourceUrl = item.document_id
      ? `${API_BASE}/api/v1/documents/${encodeURIComponent(item.document_id)}/source${page ? `#page=${encodeURIComponent(page)}` : ""}`
      : "";
    const evidence = metadata.evidence_text || item.designation || "Evidence source";
    const candidateLinks = (item.candidate_line_links || []).slice(0, 4);
    const linksMarkup = candidateLinks.length
      ? `<div class="requirement-links"><strong>${count(candidateLinks.length)} lien${candidateLinks.length > 1 ? "s" : ""} BOQ candidat${candidateLinks.length > 1 ? "s" : ""}</strong>${candidateLinks.map((link) => {
          const anchors = (link.shared_technical_anchors || []).join(", ");
          const lineSource = [link.line_source?.source_file, link.line_source?.source_page ? `p.${link.line_source.source_page}` : "", link.line_source?.source_row ? `ligne ${link.line_source.source_row}` : ""]
            .filter(Boolean).join(" · ");
          return `<span class="requirement-link"><span>Ligne ${escapeHtml(link.line_item_id || "?")} · score ${escapeHtml(link.score ?? "-")}${anchors ? ` · ${escapeHtml(anchors)}` : ""}</span><small>${escapeHtml(lineSource || "source non précisée")}</small></span>`;
        }).join("")}${candidateLinks.length < (item.candidate_line_links || []).length ? `<small>Autres liens non affichés.</small>` : ""}<small>Association technique candidate, à confirmer par le réviseur; aucune quantité, unité ou tarification n'est modifiée.</small></div>`
      : "";
    return `<tr data-requirement-id="${escapeHtml(item.id)}">
      <td><input class="requirement-designation" value="${escapeHtml(item.designation || "")}" /></td>
      <td><input class="requirement-quantity" type="number" min="0" step="any" value="${item.quantity ?? ""}" /></td>
      <td><input class="requirement-unit" value="${escapeHtml(item.unit || "")}" /></td>
      <td><span class="badge ${status === "approved" ? "ok" : status === "rejected" ? "bad" : "needs-review"}">${escapeHtml(requirementStatusLabel(status))}</span><br><small>${sourceUrl ? `<a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noreferrer">${escapeHtml(evidence)}${page ? ` · p.${escapeHtml(page)}` : ""}</a>` : escapeHtml(evidence)}</small>${linksMarkup}</td>
      <td class="requirement-actions"><button type="button" class="soft compact requirement-save">Enregistrer</button><button type="button" class="primary compact requirement-approve">Approuver</button><button type="button" class="secondary compact requirement-reject">Rejeter</button></td>
    </tr>`;
  }).join("");
  els.requirementReview.innerHTML = `<details open><summary>Revue des exigences (${count(requirements.length)})</summary><p class="review-help">Les valeurs restent liées à leur preuve source. Une correction met à jour la ligne BOQ seulement lorsqu'une correspondance de source est certaine; sinon elle reste une exigence à revoir.</p><div class="table-wrap"><table><thead><tr><th>Exigence</th><th>Qté</th><th>Unité</th><th>Preuve / état</th><th>Action</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
  els.requirementReview.querySelectorAll("tr[data-requirement-id]").forEach((row) => {
    const id = row.dataset.requirementId;
    row.querySelector(".requirement-save").addEventListener("click", () => reviewRequirement(id, row, "correct"));
    row.querySelector(".requirement-approve").addEventListener("click", () => reviewRequirement(id, row, "approve"));
    row.querySelector(".requirement-reject").addEventListener("click", () => reviewRequirement(id, row, "reject"));
  });
}

async function reviewRequirement(requirementId, row, action) {
  const reviewerId = window.prompt("Identifiant du réviseur", "estimator");
  if (!reviewerId) return;
  const reason = window.prompt(action === "reject" ? "Pourquoi cette exigence est-elle rejetée ?" : "Note de revue (facultative)", "");
  if (action === "reject" && !reason) return;
  const quantityValue = row.querySelector(".requirement-quantity").value.trim();
  const payload = {
    action,
    reviewer_id: reviewerId,
    designation: row.querySelector(".requirement-designation").value.trim(),
    quantity: quantityValue === "" ? null : Number(quantityValue),
    unit: row.querySelector(".requirement-unit").value.trim() || null,
    reason: reason || null,
  };
  try {
    await api(`/api/v1/projects/${encodeURIComponent(els.projectFilter.value)}/requirements/${encodeURIComponent(requirementId)}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    els.estimateStatus.textContent = action === "approve" ? "Exigence approuvée; actualisation de l'estimation..." : "Correction enregistrée; actualisation de l'estimation...";
    await generateEstimate();
  } catch (error) {
    window.alert(`Revue impossible : ${error.message}`);
  }
}

async function generateEstimate() {
  const projectId = els.projectFilter.value;
  if (!projectId) return;
  els.generateEstimate.disabled = true;
  els.estimateStatus.textContent = "Matching catalogue et calcul des coûts...";
  try {
    const data = await api(`/api/v1/projects/${encodeURIComponent(projectId)}/automation/run`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_currency: (els.estimateCurrency.value || "").trim().toUpperCase() || null,
        labor_pct: Number(els.estimateLabor.value || 0),
        transport_pct: Number(els.estimateTransport.value || 0),
        overhead_pct: Number(els.estimateOverhead.value || 0),
        margin_pct: Number(els.estimateMargin.value || 0),
      }),
    });
    renderEstimate(data.estimate || data);
    await loadAutomation(projectId);
    await loadPricingGap(projectId);
  } catch (error) {
    els.estimateStatus.textContent = `Estimation indisponible : ${error.message}`;
    els.estimateStatus.className = "notice bad";
  } finally {
    els.generateEstimate.disabled = false;
  }
}

async function loadInsights() {
  const data = await api("/api/v1/insights");
  
  els.priceTrends.innerHTML = '<h3>Alertes inflation</h3>' + 
    (data.inflation.length ? data.inflation.map(i => `
      <div class="insight-row">
        <span>${escapeHtml(i.item)}</span>
        <strong class="trend-up">+${i.increase}%</strong>
      </div>
    `).join("") : '<div class="empty">Aucune alerte inflation.</div>');

  els.topDeals.innerHTML = '<h3>Meilleures offres fournisseurs</h3>' + 
    (data.deals.length ? data.deals.map(d => `
      <div class="insight-row">
        <span>${escapeHtml(d.supplier)}</span>
        <strong class="trend-down">-${d.saving}% vs avg</strong>
      </div>
    `).join("") : '<div class="empty">Aucune offre calculée.</div>');
}

els.closeModal.onclick = () => els.compareModal.style.display = "none";
window.onclick = (e) => {
  if (e.target === els.compareModal) els.compareModal.style.display = "none";
  if (e.target === els.fournisseurModal) els.fournisseurModal.style.display = "none";
};
if (els.closeFournisseurModal) els.closeFournisseurModal.onclick = () => els.fournisseurModal.style.display = "none";

// ============================================================
// Fournisseurs list
// ============================================================

function renderFournisseurs(items) {
  if (!items || !items.length) {
    els.fournisseursList.innerHTML = `<div class="empty">Aucun fournisseur dans la base.</div>`;
    return;
  }
  els.fournisseursList.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Nom</th>
          <th>Réf. Fournisseur</th>
          <th>Ville</th>
          <th>Domaines</th>
          <th class="num">Produits</th>
          <th>Contact</th>
          <th>Commerciaux</th>
        </tr>
      </thead>
      <tbody>
        ${items.map(f => {
          const domaines = (f.domaines || []).join(", ") || "-";
          const comCount = (f.commerciaux || []).length;
          const phone = f.telephone || "";
          const email = f.email || "";
          const contact = [phone && `<a href="tel:${escapeHtml(phone)}">${escapeHtml(phone)}</a>`,
                           email && `<a href="mailto:${escapeHtml(email)}">${escapeHtml(email)}</a>`].filter(Boolean).join(" &nbsp; ") || "-";
          return `
          <tr class="clickable-row" data-fid="${escapeHtml(f.id)}" style="cursor:pointer">
            <td><strong>${escapeHtml(f.nom)}</strong></td>
            <td><small>${escapeHtml(f.ref_fournisseur || "-")}</small></td>
            <td>${escapeHtml(f.ville || "-")}</td>
            <td><small>${escapeHtml(domaines)}</small></td>
            <td class="num">${f.produit_count ?? "-"}</td>
            <td><small>${contact}</small></td>
            <td>${comCount ? `<span class="badge info">${comCount} commercial${comCount > 1 ? "x" : ""}</span>` : "-"}</td>
          </tr>`;
        }).join("")}
      </tbody>
    </table>`;

  for (const row of els.fournisseursList.querySelectorAll(".clickable-row")) {
    row.addEventListener("click", () => openFournisseurProfile(row.dataset.fid));
  }
}

async function loadFournisseurs() {
  const q = (els.fournisseurSearch?.value || "").trim();
  let url = `/api/v1/fournisseurs?limit=200`;
  if (q) url += `&q=${encodeURIComponent(q)}`;
  const data = await api(url);
  renderFournisseurs(data.items || []);
}

function renderPanelError(element, message) {
  if (!element) return;
  element.innerHTML = `<div class="empty">${escapeHtml(message)}</div>`;
}

// ============================================================
// Fournisseur profile modal
// ============================================================

let _fprofileAllProducts = [];

function _infoRow(label, value, isLink = false) {
  if (!value) return `<div class="finfo-row"><span class="finfo-label">${label}</span><span class="badge muted">Non renseigné</span></div>`;
  const display = isLink
    ? `<a href="${escapeHtml(value)}" target="_blank" rel="noopener">${escapeHtml(value)}</a>`
    : escapeHtml(value);
  return `<div class="finfo-row"><span class="finfo-label">${label}</span><span>${display}</span></div>`;
}

function renderFproductTable(produits) {
  if (!produits.length) {
    els.fproductList.innerHTML = `<div class="empty">Aucun produit pour ce fournisseur.</div>`;
    return;
  }
  const specsText = (p) => {
    const specs = p.specifications;
    if (specs && typeof specs === "object") {
      return Object.entries(specs).filter(([, v]) => v !== null && v !== "").map(([k, v]) => `${k}: ${v}`).join(" · ");
    }
    return [p.details, p.dimensions, p.power, p.pressure, p.temperature].filter(Boolean).join(" · ") || specs || "";
  };
  els.fproductList.innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Source</th>
          <th>Réf</th>
          <th>Désignation</th>
          <th>Marque</th>
          <th>Catégorie</th>
          <th class="num">Qté</th>
          <th>Unité</th>
          <th class="num">PU HT</th>
          <th class="num">Remise %</th>
          <th class="num">Total/Net HT</th>
          <th>Specs</th>
        </tr>
      </thead>
      <tbody>
        ${produits.map(p => `
          <tr>
            <td><small>${escapeHtml(p.source_file || "-")}</small></td>
            <td><small>${escapeHtml(p.reference || "-")}</small></td>
            <td>${escapeHtml(p.designation)}</td>
            <td>${escapeHtml(p.marque || "-")}</td>
            <td>${escapeHtml(p.categorie || "-")}</td>
            <td class="num">${money(p.quantite)}</td>
            <td>${escapeHtml(p.unite || "-")}</td>
            <td class="num">${money(p.prix_unitaire_ht)}</td>
            <td class="num">${p.remise_pct != null ? money(p.remise_pct) + "%" : "-"}</td>
            <td class="num">${money(p.prix_net_ht)}</td>
            <td><small>${escapeHtml(specsText(p) || "-")}</small></td>
          </tr>`).join("")}
      </tbody>
    </table>`;
}

async function openFournisseurProfile(fid) {
  els.fprofileName.textContent = "Chargement...";
  els.fprofileRef.textContent = "";
  els.fprofileSidebar.innerHTML = `<div class="empty">Chargement...</div>`;
  els.fproductList.innerHTML = `<div class="empty">Chargement...</div>`;
  els.fproductCount.textContent = "0";
  els.fournisseurModal.style.display = "flex";

  const profile = await api(`/api/v1/fournisseurs/${encodeURIComponent(fid)}`);

  els.fprofileName.textContent = profile.nom || "Fournisseur";
  els.fprofileRef.textContent = profile.ref_fournisseur ? `Réf: ${profile.ref_fournisseur}` : "";

  const domaines = (profile.domaines || []).join(" · ") || null;
  const commerciaux = profile.commerciaux || [];

  const isDerivedSupplier = Boolean(profile._derived);
  const needsEnrichment = !isDerivedSupplier && (!profile.telephone || !profile.email || !profile.site_web);
  const enrichBtn = isDerivedSupplier
    ? `<span class="badge muted" style="margin-top:1rem;display:block;text-align:center">Extrait des devis</span>`
    : needsEnrichment
    ? `<button id="fEnrichBtn" class="soft" style="margin-top:1rem;width:100%">Enrichir les contacts en ligne</button>`
    : `<span class="badge ok" style="margin-top:1rem;display:block;text-align:center">Contacts complets</span>`;

  els.fprofileSidebar.innerHTML = `
    <section class="fcard">
      <h4>Identité</h4>
      ${_infoRow("Nom", profile.nom)}
      ${_infoRow("Réf. catalogue", profile.ref_fournisseur)}
      ${_infoRow("SIRET", profile.siret)}
      ${_infoRow("Adresse", profile.adresse)}
      ${_infoRow("Ville", [profile.code_postal, profile.ville].filter(Boolean).join(" ") || null)}
      ${_infoRow("Téléphone", profile.telephone)}
      ${_infoRow("Email", profile.email)}
      ${_infoRow("Site web", profile.site_web, true)}
      ${domaines ? _infoRow("Domaines", domaines) : ""}
      ${enrichBtn}
    </section>
    ${commerciaux.length ? `
    <section class="fcard">
      <h4>Commerciaux (${commerciaux.length})</h4>
      ${commerciaux.map(c => `
        <div class="commercial-card">
          <strong>${escapeHtml([c.prenom, c.nom].filter(Boolean).join(" ") || "N/A")}</strong>
          ${c.role ? `<span class="badge muted">${escapeHtml(c.role)}</span>` : ""}
          ${c.zone ? `<div class="finfo-label">Zone: ${escapeHtml(c.zone)}</div>` : ""}
          ${c.telephone ? `<div><a href="tel:${escapeHtml(c.telephone)}">Tél. ${escapeHtml(c.telephone)}</a></div>` : ""}
          ${c.email ? `<div><a href="mailto:${escapeHtml(c.email)}">Email ${escapeHtml(c.email)}</a></div>` : ""}
        </div>`).join("")}
    </section>` : ""}`;

  _fprofileAllProducts = profile.produits || [];
  els.fproductCount.textContent = _fprofileAllProducts.length;
  renderFproductTable(_fprofileAllProducts);

  // Enrich button
  const enrichBtn2 = document.getElementById("fEnrichBtn");
  if (enrichBtn2) {
    enrichBtn2.addEventListener("click", async () => {
      enrichBtn2.disabled = true;
      enrichBtn2.textContent = "Recherche en cours...";
      try {
        const query = [profile.nom, profile.ville].filter(Boolean).join(" ");
        const resp = await fetch(`${API_BASE}/api/v1/fournisseurs/${fid}/enrich`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ query }),
        });
        if (resp.ok) {
          const result = await resp.json();
          enrichBtn2.textContent = "Données enrichies";
          // Re-open to refresh the sidebar
          openFournisseurProfile(fid);
        } else {
          enrichBtn2.textContent = "Erreur enrichissement";
          enrichBtn2.disabled = false;
        }
      } catch {
        enrichBtn2.textContent = "Erreur réseau";
        enrichBtn2.disabled = false;
      }
    });
  }

  // Product search filter
  els.fproductSearch.value = "";
  els.fproductSearch.oninput = () => {
    const q = els.fproductSearch.value.toLowerCase();
    const filtered = q
      ? _fprofileAllProducts.filter(p =>
          (p.designation || "").toLowerCase().includes(q) ||
          (p.reference || "").toLowerCase().includes(q) ||
          (p.marque || "").toLowerCase().includes(q))
      : _fprofileAllProducts;
    renderFproductTable(filtered);
  };
}

async function refreshAll() {
  await checkHealth();
  await Promise.all([
    safeRefresh(loadStats, () => {
      els.statDevis.textContent = "-";
      els.statImports.textContent = "-";
      els.statSucceeded.textContent = "-";
      els.statFailed.textContent = "-";
    }),
    safeRefresh(loadQualitySummary, () =>
      renderPanelError(els.qualitySummary, "Qualité indisponible. Vérifiez l'API."),
    ),
    safeRefresh(loadImports, () =>
      renderPanelError(els.importsList, "Imports indisponibles. Vérifiez l'API."),
    ),
    safeRefresh(loadRatebooks, () =>
      renderPanelError(els.ratebookList, "Sources de prix indisponibles. Vérifiez l'API."),
    ),
    safeRefresh(loadDocuments, () =>
      renderPanelError(els.devisList, "Documents indisponibles. Vérifiez l'API."),
    ),
    safeRefresh(loadFullDb, () =>
      renderPanelError(els.fullDbList, "Base indisponible. Vérifiez l'API."),
    ),
    safeRefresh(loadProjects),
    safeRefresh(loadInsights, () => {
      renderPanelError(els.priceTrends, "Indicateurs indisponibles.");
      renderPanelError(els.topDeals, "Indicateurs indisponibles.");
    }),
    safeRefresh(loadFournisseurs, () =>
      renderPanelError(els.fournisseursList, "Fournisseurs indisponibles. Vérifiez l'API."),
    ),
  ]);
}

async function safeRefresh(loader, onError) {
  try {
    await loader();
  } catch (error) {
    setApiStatus(false, "API hors ligne");
    if (onError) onError(error);
  }
}

function updateSelectedFiles() {
  const files = Array.from(els.fileInput.files || []);
  els.selectedFiles.classList.toggle("has-files", files.length > 0);
  els.selectedFiles.innerHTML = files.length
    ? files.map((file) => `<span class="file-chip">${escapeHtml(file.name)}</span>`).join("")
    : "Aucun fichier sélectionné";
}

function setDroppedFiles(files) {
  const data = new DataTransfer();
  for (const file of files) data.items.add(file);
  els.fileInput.files = data.files;
  updateSelectedFiles();
}

function syncUploadPricingKind() {
  if (!els.uploadPricingScope || !els.uploadPricingKind) return;
  const scope = els.uploadPricingScope.value;
  const options = scope === "construction_work_ratebook"
    ? [
        ["installed_work", "Ouvrage posé"],
        ["labor", "Main-d'œuvre"],
      ]
    : [["historical_estimate", "Estimation historique"]];
  const current = options.some(([value]) => value === els.uploadPricingKind.value)
    ? els.uploadPricingKind.value
    : options[0][0];
  els.uploadPricingKind.innerHTML = options
    .map(([value, label]) => `<option value="${escapeHtml(value)}">${escapeHtml(label)}</option>`)
    .join("");
  els.uploadPricingKind.value = current;
}

els.fileInput.addEventListener("change", updateSelectedFiles);
els.uploadPricingScope?.addEventListener("change", syncUploadPricingKind);
syncUploadPricingKind();

for (const eventName of ["dragenter", "dragover"]) {
  els.dropZone.addEventListener(eventName, (event) => {
    event.preventDefault();
    els.dropZone.classList.add("dragging");
  });
}

for (const eventName of ["dragleave", "drop"]) {
  els.dropZone.addEventListener(eventName, (event) => {
    event.preventDefault();
    els.dropZone.classList.remove("dragging");
  });
}

els.dropZone.addEventListener("drop", (event) => {
  setDroppedFiles(event.dataTransfer.files);
});

els.uploadForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const files = Array.from(els.fileInput.files || []);

  if (!files.length) {
    setNotice("Sélectionnez au moins un fichier.", "bad");
    return;
  }

  els.uploadButton.disabled = true;
  setNotice(`Envoi de ${files.length} fichier${files.length > 1 ? "s" : ""}...`);

  let queued = 0;
  let skipped = 0;
  for (const file of files) {
    const form = new FormData();
    form.append("file", file);
    const targetProject = els.uploadProject?.value || "";
    if (targetProject) form.append("project_id", targetProject);
    const sourceUrl = els.uploadSourceUrl?.value.trim() || "";
    if (sourceUrl) form.append("source_url", sourceUrl);
    if (els.uploadPricingScope?.value) form.append("pricing_scope", els.uploadPricingScope.value);
    if (els.uploadPricingKind?.value) form.append("pricing_kind", els.uploadPricingKind.value);

    try {
      const response = await api("/api/v1/imports/devise", { method: "POST", body: form });
      if (response.status === "skipped") {
        skipped += 1;
      } else {
        queued += 1;
      }
      setNotice(`${queued} lancé${queued > 1 ? "s" : ""}, ${skipped} ignoré${skipped > 1 ? "s" : ""}...`);
    } catch (error) {
      setNotice(`${file.name}: ${error.message}`, "bad");
    }
  }

  els.fileInput.value = "";
  updateSelectedFiles();
  if (els.uploadProject?.value) {
    els.projectFilter.value = els.uploadProject.value;
  }
  els.uploadButton.disabled = false;
  const sent = queued + skipped;
  setNotice(`${queued} lancé${queued > 1 ? "s" : ""}, ${skipped} ignoré${skipped > 1 ? "s" : ""}. Actualisation...`, sent ? "good" : "bad");
  setTimeout(refreshAll, 1200);
});

if (els.refreshAll) els.refreshAll.addEventListener("click", refreshAll);
if (els.refreshQuality) els.refreshQuality.addEventListener("click", loadQualitySummary);
if (els.saveApiBase) {
  els.saveApiBase.addEventListener("click", () => {
    API_BASE = normalizeApiBase(els.apiBaseInput?.value || API_BASE);
    if (els.apiBaseInput) {
      els.apiBaseInput.value = API_BASE;
    }
    localStorage.setItem("buniveraApiBase", API_BASE);
    setNotice(`API enregistrée : ${API_BASE}`, "good");
    refreshAll().catch((error) => setApiStatus(false, error.message));
  });
}
if (els.apiBaseInput) {
  els.apiBaseInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      els.saveApiBase?.click();
    }
  });
}
if (els.dbSearch) {
  els.dbSearch.addEventListener("input", () => {
    clearTimeout(els.dbSearch._timer);
    els.dbSearch._timer = setTimeout(() => loadFullDb().catch(() => {}), 250);
  });
}
if (els.projectFilter) els.projectFilter.addEventListener("change", loadFullDb);
if (els.generateEstimate) els.generateEstimate.addEventListener("click", generateEstimate);
if (els.anomalyFilter) els.anomalyFilter.addEventListener("change", loadFullDb);
if (els.fournisseurSearch) {
  els.fournisseurSearch.addEventListener("input", () => {
    clearTimeout(els.fournisseurSearch._timer);
    els.fournisseurSearch._timer = setTimeout(() => loadFournisseurs().catch(() => {}), 300);
  });
}

refreshAll().catch((error) => {
  setApiStatus(false, error.message);
});

setInterval(() => {
  refreshAll().catch(() => setApiStatus(false, "API hors ligne"));
}, 5000);
