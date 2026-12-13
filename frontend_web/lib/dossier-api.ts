export type BundleSummary = {
  all_files: string[];
  pdf_files: string[];
  excel_files: string[];
  rc_candidates: string[];
  descriptif_candidates: string[];
  bordereau_candidates: string[];
};

export type DossierUploadResponse = {
  dossier_id: string;
  created_at: string;
  file_count: number;
  bundle: BundleSummary;
};

export type DossierFileResponse = {
  id: string;
  file_name: string;
  size_bytes: number;
  extension: string;
  category: "pdf" | "excel" | "zip" | "other";
};

export type WorkbookOptionResponse = {
  file_name: string;
  sheet_names: string[];
  default_selected_sheets: string[];
  read_error: string | null;
};

export type DossierDetailResponse = {
  dossier_id: string;
  display_name: string;
  title_override: string | null;
  is_favorite: boolean;
  is_archived: boolean;
  created_at: string;
  file_count: number;
  bundle: BundleSummary;
  files: DossierFileResponse[];
  recommended_rc_names: string[];
  recommended_descriptif_names: string[];
  recommended_bordereau_name: string | null;
  workbooks: WorkbookOptionResponse[];
};

export type DossierListItemResponse = {
  dossier_id: string;
  display_name: string;
  title_override: string | null;
  is_favorite: boolean;
  is_archived: boolean;
  created_at: string;
  file_count: number;
  pdf_count: number;
  excel_count: number;
  latest_job_id: string | null;
  latest_job_type: string | null;
  latest_job_status: string | null;
  latest_job_updated_at: string | null;
};

export type ArtifactResponse = {
  id: string;
  kind: string;
  file_name: string;
  mime_type: string;
  size_bytes: number;
};

export type JobListItemResponse = {
  job_id: string;
  dossier_id: string;
  job_type: string;
  status: string;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
  error_message: string | null;
  artifacts: ArtifactResponse[];
};

export type JobStatusResponse = JobListItemResponse & {
  result: Record<string, unknown> | null;
};

export type JobQueuedResponse = {
  job_id: string;
  status: string;
};

export type ChatMessage = {
  role: "user" | "model";
  content: string;
};

export type ChatResponse = {
  reply: string;
  context_used: boolean;
};

export type EnrichedProductsResponse = {
  job_id: string;
  total_rows: number;
  filtered_rows: number;
  offset: number;
  limit: number;
  columns: string[];
  rows: Record<string, string>[];
  available_filters: Record<string, string[]>;
};

export type DossierBulkMutationResponse = {
  dossier_ids: string[];
  count: number;
};

export type DossierBulkRerunItemResponse = {
  dossier_id: string;
  display_name: string;
  queued_job_ids: string[];
  skipped: string[];
  errors: string[];
};

export type DossierBulkRerunResponse = {
  items: DossierBulkRerunItemResponse[];
  queued_jobs: number;
};

export async function getHealth() {
  return api<{ status: string }>("/healthz", { includeApiPrefix: false });
}

export async function listDossiers(options?: {
  limit?: number;
  includeArchived?: boolean;
}) {
  const params = new URLSearchParams();
  params.set("limit", String(options?.limit ?? 200));
  params.set("include_archived", String(options?.includeArchived ?? true));
  return api<DossierListItemResponse[]>(`/dossiers?${params.toString()}`);
}

export async function getDossier(dossierId: string) {
  return api<DossierDetailResponse>(`/dossiers/${encodeURIComponent(dossierId)}`);
}

export async function getDossierJobs(dossierId: string) {
  return api<JobListItemResponse[]>(
    `/dossiers/${encodeURIComponent(dossierId)}/jobs?limit=24`,
  );
}

export async function getJob(jobId: string) {
  return api<JobStatusResponse>(`/jobs/${encodeURIComponent(jobId)}`);
}

export async function getEnrichedProducts(
  jobId: string,
  options?: {
    search?: string;
    sheet_name?: string;
    chapter?: string;
    subchapter?: string;
    matched_pdf?: string;
    brand?: string;
    offset?: number;
    limit?: number;
  },
) {
  const params = new URLSearchParams();
  if (options?.search?.trim()) params.set("search", options.search.trim());
  if (options?.sheet_name) params.set("sheet_name", options.sheet_name);
  if (options?.chapter) params.set("chapter", options.chapter);
  if (options?.subchapter) params.set("subchapter", options.subchapter);
  if (options?.matched_pdf) params.set("matched_pdf", options.matched_pdf);
  if (options?.brand) params.set("brand", options.brand);
  params.set("offset", String(options?.offset ?? 0));
  params.set("limit", String(options?.limit ?? 200));
  return api<EnrichedProductsResponse>(
    `/jobs/${encodeURIComponent(jobId)}/enriched-products?${params.toString()}`,
  );
}

export async function uploadDossier(files: File[]) {
  const formData = new FormData();
  files.forEach((file) => {
    formData.append("files", file, file.name);
  });

  return api<DossierUploadResponse>("/dossiers", {
    method: "POST",
    body: formData,
  });
}

export async function updateDossier(
  dossierId: string,
  payload: {
    title_override?: string | null;
    is_favorite?: boolean;
    is_archived?: boolean;
  },
) {
  return api<DossierDetailResponse>(`/dossiers/${encodeURIComponent(dossierId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function bulkArchiveDossiers(dossierIds: string[], isArchived: boolean) {
  return api<DossierBulkMutationResponse>("/dossiers/bulk/archive", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      dossier_ids: dossierIds,
      is_archived: isArchived,
    }),
  });
}

export async function bulkDeleteDossiers(dossierIds: string[]) {
  return api<DossierBulkMutationResponse>("/dossiers/bulk/delete", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      dossier_ids: dossierIds,
    }),
  });
}

export async function bulkRerunDossiers(payload: {
  dossier_ids: string[];
  provider: "gemini" | "local";
  api_key: string | null;
}) {
  return api<DossierBulkRerunResponse>("/dossiers/bulk/rerun", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function bulkExportDossiers(dossierIds: string[]) {
  return apiBlob("/dossiers/bulk/export", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      dossier_ids: dossierIds,
    }),
  });
}

export async function createSynthesisJob(payload: {
  dossier_id: string;
  selected_pdf_names: string[];
  provider: "gemini" | "local";
  api_key: string | null;
}) {
  return api<JobQueuedResponse>("/jobs/synthesis", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function createEnrichmentJob(payload: {
  dossier_id: string;
  bordereau_name: string;
  selected_sheet_names: string[];
  selected_descriptif_names: string[];
}) {
  return api<JobQueuedResponse>("/jobs/enrichment", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function chatDossier(
  dossierId: string,
  payload: {
    message: string;
    api_key: string;
    history: ChatMessage[];
  },
) {
  return api<ChatResponse>(`/dossiers/${encodeURIComponent(dossierId)}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function buildArtifactUrl(artifactId: string) {
  return `/api/v1/artifacts/${encodeURIComponent(artifactId)}`;
}

async function api<T>(
  path: string,
  init?: RequestInit & {
    includeApiPrefix?: boolean;
  },
): Promise<T> {
  const includeApiPrefix = init?.includeApiPrefix ?? true;
  const url = includeApiPrefix ? `/api/v1${path}` : path;
  const response = await fetch(url, init);
  if (!response.ok) {
    throw new Error(await extractError(response));
  }
  return (await response.json()) as T;
}

async function apiBlob(
  path: string,
  init?: RequestInit & {
    includeApiPrefix?: boolean;
  },
) {
  const includeApiPrefix = init?.includeApiPrefix ?? true;
  const url = includeApiPrefix ? `/api/v1${path}` : path;
  const response = await fetch(url, init);
  if (!response.ok) {
    throw new Error(await extractError(response));
  }
  const contentDisposition = response.headers.get("content-disposition") ?? "";
  const filenameMatch = contentDisposition.match(/filename="?([^"]+)"?/i);
  return {
    blob: await response.blob(),
    filename: filenameMatch?.[1] ?? "bunivera-export.zip",
  };
}

async function extractError(response: Response) {
  try {
    const payload = (await response.json()) as { detail?: string };
    if (payload.detail) {
      return payload.detail;
    }
  } catch (_error) {
    // ignore parsing failures and fall through to text
  }

  try {
    const text = await response.text();
    return text || `HTTP ${response.status}`;
  } catch (_error) {
    return `HTTP ${response.status}`;
  }
}
