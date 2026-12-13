"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import type { ChangeEvent, DragEvent, ReactNode } from "react";
import { useDeferredValue, useEffect, useMemo, useState } from "react";
import {
  Archive,
  ArrowRight,
  Check,
  CheckSquare,
  Download,
  FileSpreadsheet,
  FileText,
  FolderOpen,
  LoaderCircle,
  Pencil,
  RefreshCw,
  Search,
  Star,
  Trash2,
  UploadCloud,
  X,
} from "lucide-react";
import { toast } from "sonner";

import {
  bulkArchiveDossiers,
  bulkDeleteDossiers,
  bulkExportDossiers,
  bulkRerunDossiers,
  getHealth,
  listDossiers,
  updateDossier,
  uploadDossier,
  type DossierDetailResponse,
  type DossierListItemResponse,
} from "@/lib/dossier-api";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

const LAST_DOSSIER_KEY = "bunivera.frontend.lastDossierId";
const STORAGE_KEY = "bunivera.frontend.config";

type FeedbackTone = "info" | "success" | "error";
type SortKey =
  | "recent_activity"
  | "newest"
  | "oldest"
  | "name_asc"
  | "name_desc"
  | "files_desc";
type StatusFilter = "all" | "idle" | "queued" | "running" | "succeeded" | "failed";
type ArchiveFilter = "active" | "archived" | "all";
type BulkAction = "archive" | "delete" | "export" | "rerun" | null;

type FeedbackState = {
  tone: FeedbackTone;
  message: string;
} | null;

export function DossierProjectsPage() {
  const router = useRouter();
  const [backendHealthy, setBackendHealthy] = useState(false);
  const [provider, setProvider] = useState<"gemini" | "local">("gemini");
  const [apiKey, setApiKey] = useState("");
  const [showApiKey, setShowApiKey] = useState(false);
  const [queuedFiles, setQueuedFiles] = useState<File[]>([]);
  const [dragActive, setDragActive] = useState(false);
  const [feedback, setFeedback] = useState<FeedbackState>(null);
  const [dossiers, setDossiers] = useState<DossierListItemResponse[]>([]);
  const [loadingProjects, setLoadingProjects] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [lastOpenedId, setLastOpenedId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [sortBy, setSortBy] = useState<SortKey>("recent_activity");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [archiveFilter, setArchiveFilter] = useState<ArchiveFilter>("active");
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState("");
  const [savingTitleId, setSavingTitleId] = useState<string | null>(null);
  const [updatingFavoriteId, setUpdatingFavoriteId] = useState<string | null>(null);
  const [updatingArchiveId, setUpdatingArchiveId] = useState<string | null>(null);
  const [bulkAction, setBulkAction] = useState<BulkAction>(null);

  const deferredSearchQuery = useDeferredValue(searchQuery);

  useEffect(() => {
    const rememberedId = window.localStorage.getItem(LAST_DOSSIER_KEY);
    setLastOpenedId(rememberedId);

    const rawConfig = window.localStorage.getItem(STORAGE_KEY);
    if (rawConfig) {
      try {
        const parsed = JSON.parse(rawConfig) as {
          provider?: "gemini" | "local";
          apiKey?: string;
        };
        if (parsed.provider === "gemini" || parsed.provider === "local") {
          setProvider(parsed.provider);
        }
        if (typeof parsed.apiKey === "string") {
          setApiKey(parsed.apiKey);
        }
      } catch (_error) {
        // ignore invalid storage
      }
    }

    void initializePage();
  }, []);

  useEffect(() => {
    window.localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        provider,
        apiKey,
      }),
    );
  }, [provider, apiKey]);

  useEffect(() => {
    setSelectedIds((current) =>
      current.filter((dossierId) => dossiers.some((item) => item.dossier_id === dossierId)),
    );
  }, [dossiers]);

  const filteredDossiers = useMemo(() => {
    const normalizedQuery = normalizeSearchText(deferredSearchQuery);

    const next = dossiers.filter((dossier) => {
      if (archiveFilter === "active" && dossier.is_archived) {
        return false;
      }
      if (archiveFilter === "archived" && !dossier.is_archived) {
        return false;
      }
      if (favoritesOnly && !dossier.is_favorite) {
        return false;
      }

      const normalizedStatus = normalizeJobStatus(dossier.latest_job_status);
      if (statusFilter !== "all" && normalizedStatus !== statusFilter) {
        return false;
      }

      if (!normalizedQuery) {
        return true;
      }

      const haystack = normalizeSearchText(
        [
          dossier.display_name,
          dossier.title_override ?? "",
          dossier.dossier_id,
          dossier.latest_job_type ?? "",
          dossier.latest_job_status ?? "",
        ].join(" "),
      );
      return haystack.includes(normalizedQuery);
    });

    next.sort((left, right) => compareDossiers(left, right, sortBy));
    return next;
  }, [archiveFilter, deferredSearchQuery, dossiers, favoritesOnly, sortBy, statusFilter]);

  const stats = useMemo(
    () => ({
      total: dossiers.length,
      favorites: dossiers.filter((item) => item.is_favorite).length,
      archived: dossiers.filter((item) => item.is_archived).length,
      selected: selectedIds.length,
    }),
    [dossiers, selectedIds.length],
  );

  const selectedDossiers = useMemo(
    () => dossiers.filter((dossier) => selectedIds.includes(dossier.dossier_id)),
    [dossiers, selectedIds],
  );

  const visibleIds = filteredDossiers.map((dossier) => dossier.dossier_id);
  const allVisibleSelected =
    visibleIds.length > 0 && visibleIds.every((dossierId) => selectedIds.includes(dossierId));
  const shouldRestoreArchive =
    selectedDossiers.length > 0 && selectedDossiers.every((dossier) => dossier.is_archived);

  async function initializePage() {
    await Promise.all([refreshBackendStatus(), refreshProjects()]);
  }

  async function refreshBackendStatus() {
    try {
      await getHealth();
      setBackendHealthy(true);
    } catch (error) {
      setBackendHealthy(false);
      publishFeedback(
        "error",
        `Backend indisponible. Vérifiez l'API FastAPI et le worker. Détail : ${readErrorMessage(error)}`,
      );
    }
  }

  async function refreshProjects() {
    setLoadingProjects(true);
    try {
      const nextDossiers = await listDossiers({
        limit: 200,
        includeArchived: true,
      });
      setDossiers(nextDossiers);
      return nextDossiers;
    } catch (error) {
      publishFeedback(
        "error",
        `Impossible de charger les projets : ${readErrorMessage(error)}`,
      );
      return [] as DossierListItemResponse[];
    } finally {
      setLoadingProjects(false);
    }
  }

  async function handleUpload() {
    if (queuedFiles.length === 0) {
      publishFeedback("info", "Ajoutez un ou plusieurs fichiers avant l'envoi.");
      return;
    }

    setUploading(true);
    try {
      const response = await uploadDossier(queuedFiles);
      window.localStorage.setItem(LAST_DOSSIER_KEY, response.dossier_id);
      setLastOpenedId(response.dossier_id);
      setQueuedFiles([]);
      publishFeedback("success", "Projet importé. Ouverture de la vue détaillée...");
      router.push(`/projects/${response.dossier_id}`);
    } catch (error) {
      publishFeedback("error", `Import impossible : ${readErrorMessage(error)}`);
    } finally {
      setUploading(false);
    }
  }

  async function handleTitleSave(dossier: DossierListItemResponse) {
    setSavingTitleId(dossier.dossier_id);
    try {
      const updated = await updateDossier(dossier.dossier_id, {
        title_override: editingTitle.trim() || null,
      });
      applyDossierUpdate(updated);
      setEditingId(null);
      setEditingTitle("");
      publishFeedback(
        "success",
        updated.title_override
          ? "Titre personnalisé enregistré."
          : "Retour au titre détecté automatiquement.",
      );
    } catch (error) {
      publishFeedback("error", `Impossible de mettre à jour le titre : ${readErrorMessage(error)}`);
    } finally {
      setSavingTitleId(null);
    }
  }

  async function handleFavoriteToggle(dossier: DossierListItemResponse) {
    setUpdatingFavoriteId(dossier.dossier_id);
    try {
      const updated = await updateDossier(dossier.dossier_id, {
        is_favorite: !dossier.is_favorite,
      });
      applyDossierUpdate(updated);
      publishFeedback(
        "success",
        updated.is_favorite ? "Projet ajouté aux favoris." : "Projet retiré des favoris.",
      );
    } catch (error) {
      publishFeedback("error", `Impossible de mettre à jour le favori : ${readErrorMessage(error)}`);
    } finally {
      setUpdatingFavoriteId(null);
    }
  }

  async function handleSingleArchiveToggle(dossier: DossierListItemResponse) {
    setUpdatingArchiveId(dossier.dossier_id);
    try {
      const updated = await updateDossier(dossier.dossier_id, {
        is_archived: !dossier.is_archived,
      });
      applyDossierUpdate(updated);
      if (updated.is_archived) {
        setSelectedIds((current) => current.filter((item) => item !== dossier.dossier_id));
      }
      publishFeedback(
        "success",
        updated.is_archived ? "Projet archivé." : "Projet restauré dans la liste active.",
      );
    } catch (error) {
      publishFeedback("error", `Impossible d'archiver ce projet : ${readErrorMessage(error)}`);
    } finally {
      setUpdatingArchiveId(null);
    }
  }

  async function handleBulkArchive() {
    if (selectedIds.length === 0) {
      publishFeedback("info", "Sélectionnez au moins un projet.");
      return;
    }

    setBulkAction("archive");
    try {
      const nextArchived = !shouldRestoreArchive;
      const response = await bulkArchiveDossiers(selectedIds, nextArchived);
      await refreshProjects();
      setSelectedIds([]);
      publishFeedback(
        "success",
        nextArchived
          ? `${response.count} projet${response.count > 1 ? "s" : ""} archivé${response.count > 1 ? "s" : ""}.`
          : `${response.count} projet${response.count > 1 ? "s" : ""} restauré${response.count > 1 ? "s" : ""}.`,
      );
    } catch (error) {
      publishFeedback("error", `Archivage impossible : ${readErrorMessage(error)}`);
    } finally {
      setBulkAction(null);
    }
  }

  async function handleBulkDelete() {
    if (selectedIds.length === 0) {
      publishFeedback("info", "Sélectionnez au moins un projet.");
      return;
    }
    const confirmed = window.confirm(
      `Supprimer définitivement ${selectedIds.length} projet${selectedIds.length > 1 ? "s" : ""} ?`,
    );
    if (!confirmed) {
      return;
    }

    setBulkAction("delete");
    try {
      const response = await bulkDeleteDossiers(selectedIds);
      if (lastOpenedId && selectedIds.includes(lastOpenedId)) {
        window.localStorage.removeItem(LAST_DOSSIER_KEY);
        setLastOpenedId(null);
      }
      await refreshProjects();
      setSelectedIds([]);
      publishFeedback(
        "success",
        `${response.count} projet${response.count > 1 ? "s" : ""} supprimé${response.count > 1 ? "s" : ""}.`,
      );
    } catch (error) {
      publishFeedback("error", `Suppression impossible : ${readErrorMessage(error)}`);
    } finally {
      setBulkAction(null);
    }
  }

  async function handleBulkRerun() {
    if (selectedIds.length === 0) {
      publishFeedback("info", "Sélectionnez au moins un projet.");
      return;
    }
    if (provider === "gemini" && !apiKey.trim()) {
      publishFeedback("info", "Ajoutez une clé Gemini avant de relancer en mode Gemini.");
      return;
    }

    setBulkAction("rerun");
    try {
      const response = await bulkRerunDossiers({
        dossier_ids: selectedIds,
        provider,
        api_key: provider === "gemini" ? apiKey.trim() : null,
      });
      await refreshProjects();
      const skippedCount = response.items.reduce((total, item) => total + item.skipped.length, 0);
      const errorCount = response.items.reduce((total, item) => total + item.errors.length, 0);
      publishFeedback(
        "success",
        `${response.queued_jobs} job${response.queued_jobs > 1 ? "s" : ""} relancé${response.queued_jobs > 1 ? "s" : ""}. ${skippedCount > 0 ? `${skippedCount} étape${skippedCount > 1 ? "s" : ""} ignorée${skippedCount > 1 ? "s" : ""}. ` : ""}${errorCount > 0 ? `${errorCount} erreur${errorCount > 1 ? "s" : ""}.` : ""}`.trim(),
      );
    } catch (error) {
      publishFeedback("error", `Relance impossible : ${readErrorMessage(error)}`);
    } finally {
      setBulkAction(null);
    }
  }

  async function handleBulkExport() {
    if (selectedIds.length === 0) {
      publishFeedback("info", "Sélectionnez au moins un projet.");
      return;
    }

    setBulkAction("export");
    try {
      const { blob, filename } = await bulkExportDossiers(selectedIds);
      const url = window.URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.URL.revokeObjectURL(url);
      publishFeedback("success", "Archive exportée avec les fichiers et derniers artifacts.");
    } catch (error) {
      publishFeedback("error", `Export impossible : ${readErrorMessage(error)}`);
    } finally {
      setBulkAction(null);
    }
  }

  function applyDossierUpdate(updated: DossierDetailResponse) {
    setDossiers((current) =>
      current.map((dossier) =>
        dossier.dossier_id === updated.dossier_id
          ? {
              ...dossier,
              display_name: updated.display_name,
              title_override: updated.title_override,
              is_favorite: updated.is_favorite,
              is_archived: updated.is_archived,
            }
          : dossier,
      ),
    );
  }

  function publishFeedback(tone: FeedbackTone, message: string) {
    setFeedback(tone === "error" ? { tone, message } : null);
    if (tone === "error") {
      toast.error(message);
      return;
    }
    if (tone === "success") {
      toast.success(message);
      return;
    }
    toast(message);
  }

  function onFilesSelected(event: ChangeEvent<HTMLInputElement>) {
    const list = event.target.files;
    if (!list) {
      return;
    }
    setQueuedFiles((current) => mergeFiles(current, Array.from(list)));
    event.target.value = "";
  }

  function handleDragState(event: DragEvent<HTMLLabelElement>, active: boolean) {
    event.preventDefault();
    event.stopPropagation();
    setDragActive(active);
  }

  function handleDrop(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    event.stopPropagation();
    setDragActive(false);
    const files = Array.from(event.dataTransfer.files ?? []);
    if (files.length === 0) {
      return;
    }
    setQueuedFiles((current) => mergeFiles(current, files));
  }

  function removeQueuedFile(signature: string) {
    setQueuedFiles((current) => current.filter((file) => fileSignature(file) !== signature));
  }

  function toggleSelection(dossierId: string) {
    setSelectedIds((current) =>
      current.includes(dossierId)
        ? current.filter((item) => item !== dossierId)
        : [...current, dossierId],
    );
  }

  function toggleSelectVisible() {
    if (filteredDossiers.length === 0) {
      return;
    }
    setSelectedIds((current) => {
      const currentSet = new Set(current);
      if (allVisibleSelected) {
        visibleIds.forEach((dossierId) => currentSet.delete(dossierId));
      } else {
        visibleIds.forEach((dossierId) => currentSet.add(dossierId));
      }
      return Array.from(currentSet);
    });
  }

  function startEditing(dossier: DossierListItemResponse) {
    setEditingId(dossier.dossier_id);
    setEditingTitle(dossier.title_override ?? dossier.display_name);
  }

  function cancelEditing() {
    setEditingId(null);
    setEditingTitle("");
  }

  return (
    <div className="min-h-screen">
      <div className="flex min-h-screen w-full flex-col gap-4 px-4 py-4 sm:px-6 lg:px-8">
        <header className="hero-sheen shell-card rounded-lg px-5 py-5">
          <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="outline" className="bg-background/80">
                  Projets
                </Badge>
                <Badge variant={backendHealthy ? "success" : "destructive"}>
                  {backendHealthy ? "Backend prêt" : "Backend indisponible"}
                </Badge>
                <Badge variant="outline">{stats.total} total</Badge>
                {stats.favorites > 0 ? (
                  <Badge variant="outline">{stats.favorites} favori{stats.favorites > 1 ? "s" : ""}</Badge>
                ) : null}
                {stats.archived > 0 ? (
                  <Badge variant="outline">{stats.archived} archivé{stats.archived > 1 ? "s" : ""}</Badge>
                ) : null}
                {stats.selected > 0 ? (
                  <Badge variant="warning">
                    {stats.selected} sélectionné{stats.selected > 1 ? "s" : ""}
                  </Badge>
                ) : null}
              </div>
              <div className="space-y-1">
                <h1 className="font-display text-2xl font-semibold tracking-normal text-balance md:text-3xl">
                  Bibliothèque projets
                </h1>
                <p className="text-sm text-muted-foreground">
                  Importer, retrouver et ouvrir un projet.
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Button asChild type="button" variant="secondary" size="sm">
                <Link href="/workspace">Espace entreprise</Link>
              </Button>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => {
                  void refreshBackendStatus();
                  void refreshProjects();
                }}
                disabled={loadingProjects}
              >
                {loadingProjects ? (
                  <LoaderCircle className="h-4 w-4 animate-spin" />
                ) : (
                  <RefreshCw className="h-4 w-4" />
                )}
                Actualiser
              </Button>
            </div>
          </div>
        </header>

        {feedback?.tone === "error" ? (
          <div
            className={cn(
              "rounded-lg border px-4 py-3 text-sm",
              "border-destructive/20 bg-[hsl(var(--destructive)/0.08)]",
            )}
          >
            {feedback.message}
          </div>
        ) : null}

        <div className="grid flex-1 gap-4 xl:grid-cols-[320px_minmax(0,1fr)] 2xl:grid-cols-[360px_minmax(0,1fr)]">
          <Card>
            <CardHeader>
              <div className="flex items-start justify-between gap-3">
                <div className="space-y-2">
                  <p className="text-xs font-medium uppercase tracking-normal text-muted-foreground">
                    Import
                  </p>
                  <CardTitle>Importer</CardTitle>
                  <CardDescription>Ajoutez les fichiers d&apos;un projet.</CardDescription>
                </div>
                <UploadCloud className="h-5 w-5 text-muted-foreground" />
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <label
                className={cn(
                  "flex min-h-[170px] cursor-pointer flex-col items-center justify-center rounded-lg border border-dashed px-5 py-6 text-center transition-colors",
                  dragActive
                    ? "border-primary bg-primary/5"
                    : "border-border bg-secondary/25 hover:bg-secondary/45",
                )}
                onDragEnter={(event) => handleDragState(event, true)}
                onDragLeave={(event) => handleDragState(event, false)}
                onDragOver={(event) => handleDragState(event, true)}
                onDrop={handleDrop}
              >
                <input type="file" multiple className="sr-only" onChange={onFilesSelected} />
                <div className="rounded-lg bg-background p-3 text-primary shadow-soft">
                  <UploadCloud className="h-6 w-6" />
                </div>
                <p className="mt-3 font-medium text-foreground">Glissez ou cliquez</p>
                <p className="mt-1 max-w-xs text-sm text-muted-foreground">
                  PDF, DOCX, XLSX ou ZIP.
                </p>
              </label>

              <div className="rounded-lg border border-border bg-secondary/30 p-3.5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <p className="text-sm font-medium text-foreground">
                    {queuedFiles.length > 0
                      ? `${queuedFiles.length} fichier${queuedFiles.length > 1 ? "s" : ""}`
                      : "Aucun fichier"}
                  </p>
                  <Button
                    type="button"
                    size="sm"
                    onClick={() => void handleUpload()}
                    disabled={queuedFiles.length === 0 || uploading}
                  >
                    {uploading ? (
                      <LoaderCircle className="h-4 w-4 animate-spin" />
                    ) : (
                      <UploadCloud className="h-4 w-4" />
                    )}
                    {uploading ? "Import..." : "Importer"}
                  </Button>
                </div>

                {queuedFiles.length > 0 ? (
                  <div className="mt-3 space-y-1.5">
                    {queuedFiles.map((file) => {
                      const signature = fileSignature(file);
                      return (
                        <div
                          key={signature}
                          className="flex items-center justify-between gap-3 rounded-lg border border-border bg-background px-3 py-2.5"
                        >
                          <div className="min-w-0">
                            <p className="truncate text-sm font-medium text-foreground">
                              {file.name}
                            </p>
                            <p className="mt-1 text-xs text-muted-foreground">
                              {formatBytes(file.size)}
                            </p>
                          </div>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            onClick={() => removeQueuedFile(signature)}
                          >
                            Enlever
                          </Button>
                        </div>
                      );
                    })}
                  </div>
                ) : null}
              </div>
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                <div className="space-y-2">
                  <p className="text-xs font-medium uppercase tracking-normal text-muted-foreground">
                    Liste
                  </p>
                  <CardTitle>Projets</CardTitle>
                  <CardDescription>Recherche, filtres et actions groupées.</CardDescription>
                </div>
                <Badge variant="outline">
                  {filteredDossiers.length} visible{filteredDossiers.length > 1 ? "s" : ""} /{" "}
                  {dossiers.length}
                </Badge>
              </div>
            </CardHeader>
            <CardContent className="space-y-4">
              <div className="grid gap-3 xl:grid-cols-[minmax(0,2.2fr)_repeat(3,minmax(0,160px))]">
                <div className="space-y-2">
                  <Label htmlFor="project-search">Recherche</Label>
                  <div className="relative">
                    <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                    <Input
                      id="project-search"
                      value={searchQuery}
                      onChange={(event) => setSearchQuery(event.target.value)}
                      placeholder="Nom, id, statut, type de job..."
                      className="pl-9"
                    />
                  </div>
                </div>

                <div className="space-y-2">
                  <Label>Trier par</Label>
                  <Select value={sortBy} onValueChange={(value) => setSortBy(value as SortKey)}>
                    <SelectTrigger>
                      <SelectValue placeholder="Choisir un tri" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="recent_activity">Activité récente</SelectItem>
                      <SelectItem value="newest">Plus récents</SelectItem>
                      <SelectItem value="oldest">Plus anciens</SelectItem>
                      <SelectItem value="name_asc">Nom A → Z</SelectItem>
                      <SelectItem value="name_desc">Nom Z → A</SelectItem>
                      <SelectItem value="files_desc">Plus de fichiers</SelectItem>
                    </SelectContent>
                  </Select>
                </div>

                <div className="space-y-2">
                  <Label>Statut</Label>
                  <Select
                    value={statusFilter}
                    onValueChange={(value) => setStatusFilter(value as StatusFilter)}
                  >
                    <SelectTrigger>
                      <SelectValue placeholder="Tous les statuts" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="all">Tous</SelectItem>
                      <SelectItem value="idle">Sans job</SelectItem>
                      <SelectItem value="queued">Queued</SelectItem>
                      <SelectItem value="running">Running</SelectItem>
                      <SelectItem value="succeeded">Succeeded</SelectItem>
                      <SelectItem value="failed">Failed</SelectItem>
                    </SelectContent>
                  </Select>
                </div>

                <div className="space-y-2">
                  <Label>Affichage</Label>
                  <Select
                    value={archiveFilter}
                    onValueChange={(value) => setArchiveFilter(value as ArchiveFilter)}
                  >
                    <SelectTrigger>
                      <SelectValue placeholder="Actifs" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="active">Actifs</SelectItem>
                      <SelectItem value="archived">Archivés</SelectItem>
                      <SelectItem value="all">Tous</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  variant={favoritesOnly ? "default" : "secondary"}
                  size="sm"
                  onClick={() => setFavoritesOnly((current) => !current)}
                >
                  <Star className="h-4 w-4" />
                  {favoritesOnly ? "Favoris" : "Tous"}
                </Button>
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={toggleSelectVisible}
                  disabled={filteredDossiers.length === 0}
                >
                  <CheckSquare className="h-4 w-4" />
                  {allVisibleSelected ? "Désélectionner" : "Sélectionner visibles"}
                </Button>
                {selectedIds.length > 0 ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => setSelectedIds([])}
                  >
                    <X className="h-4 w-4" />
                    Effacer
                  </Button>
                ) : null}
              </div>

              {selectedIds.length > 0 ? (
                <div className="rounded-lg border border-border bg-secondary/30 p-3.5">
                  <div className="flex flex-col gap-3">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <p className="text-sm font-medium text-foreground">
                        {selectedIds.length} projet{selectedIds.length > 1 ? "s" : ""} sélectionné
                        {selectedIds.length > 1 ? "s" : ""}
                      </p>
                      <Badge variant="outline">{shouldRestoreArchive ? "Restaurer" : "Archiver"}</Badge>
                    </div>

                    <div className="grid gap-3 xl:grid-cols-[minmax(0,160px)_minmax(0,1fr)]">
                      <div className="space-y-2">
                        <Label>Moteur de relance</Label>
                        <Select
                          value={provider}
                          onValueChange={(value) => {
                            if (value === "gemini" || value === "local") {
                              setProvider(value);
                            }
                          }}
                        >
                          <SelectTrigger className="h-8">
                            <SelectValue placeholder="Choisir un moteur" />
                          </SelectTrigger>
                          <SelectContent>
                            <SelectItem value="gemini">Gemini</SelectItem>
                            <SelectItem value="local">Local</SelectItem>
                          </SelectContent>
                        </Select>
                      </div>

                      {provider === "gemini" ? (
                        <div className="space-y-2">
                          <Label>Clé Gemini</Label>
                          <div className="flex gap-2">
                            <Input
                              className="h-8"
                              value={apiKey}
                              type={showApiKey ? "text" : "password"}
                              placeholder="Renseigner la clé API"
                              onChange={(event) => setApiKey(event.target.value)}
                            />
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              onClick={() => setShowApiKey((current) => !current)}
                            >
                              {showApiKey ? "Masquer" : "Voir"}
                            </Button>
                          </div>
                        </div>
                      ) : (
                        <div className="rounded-lg border border-border bg-background px-3 py-2 text-sm text-muted-foreground">
                          Le mode local ne demande pas de clé.
                        </div>
                      )}
                    </div>

                    <div className="flex flex-wrap gap-2">
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        onClick={() => void handleBulkArchive()}
                        disabled={bulkAction !== null}
                      >
                        {bulkAction === "archive" ? (
                          <LoaderCircle className="h-4 w-4 animate-spin" />
                        ) : (
                          <Archive className="h-4 w-4" />
                        )}
                        {shouldRestoreArchive ? "Restaurer" : "Archiver"}
                      </Button>
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        onClick={() => void handleBulkExport()}
                        disabled={bulkAction !== null}
                      >
                        {bulkAction === "export" ? (
                          <LoaderCircle className="h-4 w-4 animate-spin" />
                        ) : (
                          <Download className="h-4 w-4" />
                        )}
                        Exporter
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        onClick={() => void handleBulkRerun()}
                        disabled={bulkAction !== null}
                      >
                        {bulkAction === "rerun" ? (
                          <LoaderCircle className="h-4 w-4 animate-spin" />
                        ) : (
                          <RefreshCw className="h-4 w-4" />
                        )}
                        Relancer
                      </Button>
                      <Button
                        type="button"
                        variant="destructive"
                        size="sm"
                        onClick={() => void handleBulkDelete()}
                        disabled={bulkAction !== null}
                      >
                        {bulkAction === "delete" ? (
                          <LoaderCircle className="h-4 w-4 animate-spin" />
                        ) : (
                          <Trash2 className="h-4 w-4" />
                        )}
                        Supprimer
                      </Button>
                    </div>
                  </div>
                </div>
              ) : null}

              {loadingProjects ? (
                <div className="flex min-h-[280px] items-center justify-center rounded-lg border border-dashed border-border bg-secondary/25">
                  <div className="flex items-center gap-3 text-sm text-muted-foreground">
                    <LoaderCircle className="h-4 w-4 animate-spin" />
                    Chargement des projets...
                  </div>
                </div>
              ) : filteredDossiers.length > 0 ? (
                <div className="grid gap-4 lg:grid-cols-2 2xl:grid-cols-3">
                  {filteredDossiers.map((dossier) => {
                    const latestVariant = jobStatusVariant(dossier.latest_job_status);
                    const isLastOpened = dossier.dossier_id === lastOpenedId;
                    const isSelected = selectedIds.includes(dossier.dossier_id);
                    const isEditing = editingId === dossier.dossier_id;
                    const favoriteBusy = updatingFavoriteId === dossier.dossier_id;
                    const archiveBusy = updatingArchiveId === dossier.dossier_id;
                    const savingTitle = savingTitleId === dossier.dossier_id;

                    return (
                      <div
                        key={dossier.dossier_id}
                        className={cn(
                          "rounded-lg border p-4 transition-colors",
                          dossier.is_archived
                            ? "border-border bg-secondary/20"
                            : "border-border bg-secondary/25 hover:bg-secondary/45",
                          isSelected && "border-primary/35 bg-primary/5",
                        )}
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="flex min-w-0 items-start gap-3">
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon"
                              className="mt-0.5 shrink-0"
                              onClick={() => toggleSelection(dossier.dossier_id)}
                              aria-label={isSelected ? "Désélectionner" : "Sélectionner"}
                            >
                              {isSelected ? (
                                <CheckSquare className="h-4 w-4" />
                              ) : (
                                <div className="h-4 w-4 rounded-sm border border-border" />
                              )}
                            </Button>

                            <div className="min-w-0 space-y-2">
                              <div className="flex flex-wrap items-center gap-2">
                                {isLastOpened ? <Badge variant="success">Dernier ouvert</Badge> : null}
                                {dossier.is_favorite ? <Badge variant="warning">Favori</Badge> : null}
                                {dossier.is_archived ? <Badge variant="outline">Archivé</Badge> : null}
                                {dossier.latest_job_status ? (
                                  <Badge variant={latestVariant}>{dossier.latest_job_status}</Badge>
                                ) : null}
                              </div>

                              {isEditing ? (
                                <div className="space-y-3">
                                  <Input
                                    value={editingTitle}
                                    onChange={(event) => setEditingTitle(event.target.value)}
                                    placeholder="Nom du projet"
                                  />
                                  <div className="flex flex-wrap gap-2">
                                    <Button
                                      type="button"
                                      size="sm"
                                      onClick={() => void handleTitleSave(dossier)}
                                      disabled={savingTitle}
                                    >
                                      {savingTitle ? (
                                        <LoaderCircle className="h-4 w-4 animate-spin" />
                                      ) : (
                                        <Check className="h-4 w-4" />
                                      )}
                                      Enregistrer
                                    </Button>
                                    <Button
                                      type="button"
                                      variant="secondary"
                                      size="sm"
                                      onClick={cancelEditing}
                                      disabled={savingTitle}
                                    >
                                      Annuler
                                    </Button>
                                  </div>
                                  <p className="text-xs text-muted-foreground">
                                    Vide = titre automatique.
                                  </p>
                                </div>
                              ) : (
                                <div>
                                  <h3 className="font-display text-lg font-semibold tracking-normal text-foreground">
                                    {deriveProjectTitle(dossier)}
                                  </h3>
                                  <p className="mt-1 text-sm text-muted-foreground">
                                    Créé le {formatDate(dossier.created_at)}
                                  </p>
                                </div>
                              )}
                            </div>
                          </div>

                          <div className="flex shrink-0 items-center gap-1">
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon"
                              onClick={() => void handleFavoriteToggle(dossier)}
                              disabled={favoriteBusy}
                              aria-label={dossier.is_favorite ? "Retirer des favoris" : "Ajouter aux favoris"}
                            >
                              {favoriteBusy ? (
                                <LoaderCircle className="h-4 w-4 animate-spin" />
                              ) : (
                                <Star
                                  className={cn("h-4 w-4", dossier.is_favorite && "fill-current")}
                                />
                              )}
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon"
                              onClick={() => startEditing(dossier)}
                              disabled={isEditing}
                              aria-label="Renommer le projet"
                            >
                              <Pencil className="h-4 w-4" />
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon"
                              onClick={() => void handleSingleArchiveToggle(dossier)}
                              disabled={archiveBusy}
                              aria-label={dossier.is_archived ? "Restaurer le projet" : "Archiver le projet"}
                            >
                              {archiveBusy ? (
                                <LoaderCircle className="h-4 w-4 animate-spin" />
                              ) : (
                                <Archive className="h-4 w-4" />
                              )}
                            </Button>
                          </div>
                        </div>

                        <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-muted-foreground">
                          <span className="inline-flex items-center gap-1">
                            <FolderOpen className="h-3.5 w-3.5" />
                            {dossier.file_count}
                          </span>
                          <span className="inline-flex items-center gap-1">
                            <FileText className="h-3.5 w-3.5" />
                            {dossier.pdf_count}
                          </span>
                          <span className="inline-flex items-center gap-1">
                            <FileSpreadsheet className="h-3.5 w-3.5" />
                            {dossier.excel_count}
                          </span>
                          <span className="truncate">
                            {dossier.latest_job_type ? `Job ${dossier.latest_job_type}` : "Sans job"}
                          </span>
                        </div>

                        <div className="mt-4 flex justify-end">
                          <Button asChild size="sm">
                            <Link href={`/projects/${dossier.dossier_id}`}>
                              Ouvrir
                              <ArrowRight className="h-4 w-4" />
                            </Link>
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <EmptyMessage>
                  Aucun projet ne correspond aux filtres actuels. Ajustez la recherche, les
                  favoris ou l&apos;affichage des archives.
                </EmptyMessage>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}

function EmptyMessage({ children }: { children: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-border bg-secondary/25 px-4 py-4 text-sm leading-5 text-muted-foreground">
      {children}
    </div>
  );
}

function deriveProjectTitle(dossier: DossierListItemResponse) {
  return dossier.display_name?.trim() || `Projet ${compactId(dossier.dossier_id)}`;
}

function compactId(value: string) {
  return value.slice(0, 8);
}

function jobStatusVariant(status: string | null) {
  const normalized = status?.toLowerCase();
  if (normalized === "succeeded") {
    return "success" as const;
  }
  if (normalized === "failed") {
    return "destructive" as const;
  }
  if (normalized === "queued" || normalized === "running") {
    return "warning" as const;
  }
  return "outline" as const;
}

function normalizeJobStatus(status: string | null) {
  const normalized = status?.toLowerCase();
  if (
    normalized === "queued" ||
    normalized === "running" ||
    normalized === "succeeded" ||
    normalized === "failed"
  ) {
    return normalized;
  }
  return "idle";
}

function normalizeSearchText(value: string) {
  return value
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .trim();
}

function compareDossiers(
  left: DossierListItemResponse,
  right: DossierListItemResponse,
  sortBy: SortKey,
) {
  if (sortBy === "recent_activity") {
    return compareDates(right.latest_job_updated_at ?? right.created_at, left.latest_job_updated_at ?? left.created_at);
  }
  if (sortBy === "newest") {
    return compareDates(right.created_at, left.created_at);
  }
  if (sortBy === "oldest") {
    return compareDates(left.created_at, right.created_at);
  }
  if (sortBy === "name_asc") {
    return deriveProjectTitle(left).localeCompare(deriveProjectTitle(right), "fr", {
      sensitivity: "base",
    });
  }
  if (sortBy === "name_desc") {
    return deriveProjectTitle(right).localeCompare(deriveProjectTitle(left), "fr", {
      sensitivity: "base",
    });
  }
  if (sortBy === "files_desc") {
    return right.file_count - left.file_count || compareDates(right.created_at, left.created_at);
  }
  return 0;
}

function compareDates(left: string | null, right: string | null) {
  return new Date(left ?? 0).getTime() - new Date(right ?? 0).getTime();
}

function fileSignature(file: File) {
  return `${file.name}:${file.size}:${file.lastModified}`;
}

function mergeFiles(existing: File[], incoming: File[]) {
  const map = new Map(existing.map((file) => [fileSignature(file), file]));
  incoming.forEach((file) => {
    map.set(fileSignature(file), file);
  });
  return Array.from(map.values());
}

function formatBytes(bytes: number) {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return "0 B";
  }
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  const digits = value >= 10 || unitIndex === 0 ? 0 : 1;
  return `${value.toFixed(digits)} ${units[unitIndex]}`;
}

function formatDate(value: string | null) {
  if (!value) {
    return "n/a";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat("fr-FR", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

function readErrorMessage(error: unknown) {
  if (error instanceof Error) {
    return error.message;
  }
  return "Erreur inconnue";
}
