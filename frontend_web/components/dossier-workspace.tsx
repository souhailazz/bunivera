"use client";

import Link from "next/link";
import type { CSSProperties, ReactNode } from "react";
import { startTransition, useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ArrowUpRight,
  Bot,
  Check,
  FileArchive,
  FileSpreadsheet,
  FileText,
  LoaderCircle,
  RefreshCw,
  Send,
  Sparkles,
} from "lucide-react";
import { toast } from "sonner";

import {
  buildArtifactUrl,
  chatDossier,
  createEnrichmentJob,
  createSynthesisJob,
  getDossier,
  getEnrichedProducts,
  getDossierJobs,
  getHealth,
  getJob,
  type ArtifactResponse,
  type ChatMessage,
  type DossierDetailResponse,
  type EnrichedProductsResponse,
  type JobListItemResponse,
  type JobStatusResponse,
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
import { ScrollArea } from "@/components/ui/scroll-area";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

const STORAGE_KEY = "bunivera.frontend.config";
const LAST_DOSSIER_KEY = "bunivera.frontend.lastDossierId";

type SelectionState = {
  rcNames: string[];
  descriptifNames: string[];
  bordereauName: string;
  sheetNames: string[];
};

type FeedbackTone = "info" | "success" | "error";

type FeedbackState = {
  tone: FeedbackTone;
  message: string;
} | null;

type DossierWorkspaceProps = {
  dossierId: string;
};

export function DossierWorkspace({ dossierId }: DossierWorkspaceProps) {
  const [backendHealthy, setBackendHealthy] = useState(false);
  const [provider, setProvider] = useState<"gemini" | "local">("gemini");
  const [apiKey, setApiKey] = useState("");
  const [showApiKey, setShowApiKey] = useState(false);
  const [feedback, setFeedback] = useState<FeedbackState>(null);
  const [activeDossier, setActiveDossier] = useState<DossierDetailResponse | null>(null);
  const [selection, setSelection] = useState<SelectionState>({
    rcNames: [],
    descriptifNames: [],
    bordereauName: "",
    sheetNames: [],
  });
  const [jobs, setJobs] = useState<JobListItemResponse[]>([]);
  const [jobDetails, setJobDetails] = useState<Record<string, JobStatusResponse>>({});
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [loadingDossier, setLoadingDossier] = useState(false);
  const [submittingSynthesis, setSubmittingSynthesis] = useState(false);
  const [submittingEnrichment, setSubmittingEnrichment] = useState(false);
  const [rerunningAll, setRerunningAll] = useState(false);

  const liveJobs = jobs.filter((job) => job.status === "queued" || job.status === "running");
  const latestSynthesisJobId = findLatestJobId(jobs, "synthesis");
  const latestEnrichmentJobId = findLatestJobId(jobs, "enrichment");
  const latestSynthesisJob = latestSynthesisJobId ? jobDetails[latestSynthesisJobId] ?? null : null;
  const latestEnrichmentJob = latestEnrichmentJobId ? jobDetails[latestEnrichmentJobId] ?? null : null;
  const selectedJob = selectedJobId ? jobDetails[selectedJobId] ?? null : null;
  const selectedWorkbook =
    activeDossier?.workbooks.find((workbook) => workbook.file_name === selection.bordereauName) ??
    null;

  useEffect(() => {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw) {
      try {
        const parsed = JSON.parse(raw) as {
          provider?: "gemini" | "local";
          apiKey?: string;
        };
        if (parsed.provider === "local" || parsed.provider === "gemini") {
          setProvider(parsed.provider);
        }
        if (typeof parsed.apiKey === "string") {
          setApiKey(parsed.apiKey);
        }
      } catch (_error) {
        // ignore invalid storage
      }
    }
    void refreshBackendStatus();
  }, []);

  useEffect(() => {
    if (!dossierId) {
      return;
    }
    setActiveDossier(null);
    setJobs([]);
    setJobDetails({});
    setSelectedJobId(null);
    void loadDossierById(dossierId, true);
  }, [dossierId]);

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
    if (!activeDossier?.dossier_id || liveJobs.length === 0) {
      return;
    }

    const timer = window.setInterval(() => {
      void refreshJobsForDossier(activeDossier.dossier_id, { silent: true });
    }, 1800);

    return () => window.clearInterval(timer);
  }, [activeDossier?.dossier_id, liveJobs.length]);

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

  async function loadDossierById(dossierId: string, remember = true) {
    setLoadingDossier(true);
    try {
      const dossier = await getDossier(dossierId);
      setActiveDossier(dossier);
      setSelection(createSelectionState(dossier));
      if (remember) {
        window.localStorage.setItem(LAST_DOSSIER_KEY, dossierId);
      }
      await refreshJobsForDossier(dossierId, { silent: true });
    } catch (error) {
      setActiveDossier(null);
      setJobs([]);
      setJobDetails({});
      setSelectedJobId(null);
      publishFeedback(
        "error",
        `Impossible de charger le dossier ${compactId(dossierId)} : ${readErrorMessage(error)}`,
      );
    } finally {
      setLoadingDossier(false);
    }
  }

  async function refreshJobsForDossier(
    dossierId: string,
    options: {
      silent: boolean;
    },
  ) {
    try {
      const nextJobs = await getDossierJobs(dossierId);
      setJobs(nextJobs);

      const nextSelectedJobId =
        selectedJobId && nextJobs.some((job) => job.job_id === selectedJobId)
          ? selectedJobId
          : nextJobs[0]?.job_id ?? null;
      startTransition(() => {
        setSelectedJobId(nextSelectedJobId);
      });

      const detailTargets = unique(
        [
          nextSelectedJobId,
          findLatestJobId(nextJobs, "synthesis"),
          findLatestJobId(nextJobs, "enrichment"),
          ...nextJobs
            .filter((job) => job.status === "queued" || job.status === "running")
            .map((job) => job.job_id),
        ].filter(Boolean) as string[],
      );

      for (const jobId of detailTargets) {
        await ensureJobDetail(jobId);
      }

      if (!options.silent) {
        toast.success("Historique des jobs actualisé.");
      }
    } catch (error) {
      publishFeedback(
        "error",
        `Impossible de charger les jobs du dossier : ${readErrorMessage(error)}`,
      );
    }
  }

  async function ensureJobDetail(jobId: string) {
    try {
      const detail = await getJob(jobId);
      setJobDetails((current) => ({
        ...current,
        [jobId]: detail,
      }));
      return detail;
    } catch (_error) {
      return null;
    }
  }

  async function handleSynthesisSubmit() {
    const blocker = getSynthesisBlocker();
    if (blocker) {
      publishFeedback("info", blocker);
      return;
    }
    const currentDossierId = activeDossier?.dossier_id;
    if (!currentDossierId) {
      publishFeedback("info", "Chargez un projet avant de lancer une synthèse.");
      return;
    }

    setSubmittingSynthesis(true);
    try {
      const queued = await queueSynthesisJob();
      await refreshJobsForDossier(currentDossierId, { silent: true });
      publishFeedback(
        "success",
        `Job de synthèse ${compactId(queued.job_id)} envoyé au worker.`,
      );
    } catch (error) {
      publishFeedback(
        "error",
        `Échec du lancement de la synthèse : ${readErrorMessage(error)}`,
      );
    } finally {
      setSubmittingSynthesis(false);
    }
  }

  async function handleEnrichmentSubmit() {
    const blocker = getEnrichmentBlocker();
    if (blocker) {
      publishFeedback("info", blocker);
      return;
    }
    const currentDossierId = activeDossier?.dossier_id;
    if (!currentDossierId) {
      publishFeedback("info", "Chargez un projet avant de lancer un enrichissement.");
      return;
    }

    setSubmittingEnrichment(true);
    try {
      const queued = await queueEnrichmentJob();
      await refreshJobsForDossier(currentDossierId, { silent: true });
      publishFeedback(
        "success",
        `Job d'enrichissement ${compactId(queued.job_id)} envoyé au worker.`,
      );
    } catch (error) {
      publishFeedback(
        "error",
        `Échec du lancement de l'enrichissement : ${readErrorMessage(error)}`,
      );
    } finally {
      setSubmittingEnrichment(false);
    }
  }

  function getSynthesisBlocker() {
    if (!activeDossier) {
      return "Chargez un projet avant de lancer une synthèse.";
    }
    if (selectedPdfNames.length === 0) {
      return "Sélectionnez au moins un document PDF ou DOCX.";
    }
    if (provider === "gemini" && !apiKey.trim()) {
      return "La clé Gemini est requise en mode Gemini.";
    }
    return null;
  }

  function getEnrichmentBlocker() {
    if (!activeDossier) {
      return "Chargez un projet avant de lancer un enrichissement.";
    }
    if (!selection.bordereauName) {
      return "Choisissez un bordereau Excel.";
    }
    if (selection.descriptifNames.length === 0) {
      return "Sélectionnez au moins un descriptif PDF.";
    }
    return null;
  }

  async function queueSynthesisJob() {
    if (!activeDossier) {
      throw new Error("Projet introuvable.");
    }
    return createSynthesisJob({
      dossier_id: activeDossier.dossier_id,
      selected_pdf_names: selectedPdfNames,
      provider,
      api_key: provider === "gemini" ? apiKey.trim() : null,
    });
  }

  async function queueEnrichmentJob() {
    if (!activeDossier) {
      throw new Error("Projet introuvable.");
    }
    return createEnrichmentJob({
      dossier_id: activeDossier.dossier_id,
      bordereau_name: selection.bordereauName,
      selected_sheet_names: selection.sheetNames,
      selected_descriptif_names: selection.descriptifNames,
    });
  }

  async function handleRerunEverything() {
    const currentDossierId = activeDossier?.dossier_id;
    if (!currentDossierId) {
      publishFeedback("info", "Chargez un projet avant de relancer les traitements.");
      return;
    }

    const synthesisBlocker = getSynthesisBlocker();
    const enrichmentBlocker = getEnrichmentBlocker();
    if (synthesisBlocker && enrichmentBlocker) {
      publishFeedback(
        "info",
        `${synthesisBlocker} ${enrichmentBlocker}`,
      );
      return;
    }

    setRerunningAll(true);
    try {
      const launched: string[] = [];
      const skipped: string[] = [];

      if (!synthesisBlocker) {
        const queued = await queueSynthesisJob();
        launched.push(`synthèse ${compactId(queued.job_id)}`);
      } else {
        skipped.push(`Synthèse ignorée: ${synthesisBlocker}`);
      }

      if (!enrichmentBlocker) {
        const queued = await queueEnrichmentJob();
        launched.push(`enrichissement ${compactId(queued.job_id)}`);
      } else {
        skipped.push(`Enrichissement ignoré: ${enrichmentBlocker}`);
      }

      await refreshJobsForDossier(currentDossierId, { silent: true });
      if (skipped.length === 0) {
        publishFeedback(
          "success",
          `Traitements relancés: ${launched.join(" puis ")}.`,
        );
        return;
      }
      publishFeedback(
        "info",
        `Traitements relancés: ${launched.join(", ")}. ${skipped.join(" ")}`,
      );
    } catch (error) {
      publishFeedback(
        "error",
        `Échec de la relance globale : ${readErrorMessage(error)}`,
      );
    } finally {
      setRerunningAll(false);
    }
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

  function toggleNamedSelection(
    kind: "rcNames" | "descriptifNames" | "sheetNames",
    value: string,
  ) {
    setSelection((current) => {
      const next = new Set(current[kind]);
      if (next.has(value)) {
        next.delete(value);
      } else {
        next.add(value);
      }
      return {
        ...current,
        [kind]: Array.from(next),
      };
    });
  }

  function updateBordereau(name: string) {
    const workbook =
      activeDossier?.workbooks.find((item) => item.file_name === name) ?? null;
    setSelection((current) => ({
      ...current,
      bordereauName: name,
      sheetNames: workbook?.default_selected_sheets ?? [],
    }));
  }

  const pageTitle = activeDossier
    ? deriveDossierTitle(activeDossier)
    : "Préparez votre prochain dossier";
  const selectedPdfNames = unique([...selection.rcNames, ...selection.descriptifNames]);
  const synthesisReady =
    !!activeDossier &&
    selectedPdfNames.length > 0 &&
    (provider === "local" || apiKey.trim().length > 0);
  const enrichmentReady =
    !!activeDossier &&
    !!selection.bordereauName &&
    selection.descriptifNames.length > 0;
  const rerunReady = synthesisReady || enrichmentReady;
  const initialTab = latestSynthesisJob ? "synthesis" : latestEnrichmentJob ? "enrichment" : "history";
  const synthesisHint = !activeDossier
    ? "Ouvrez un dossier pour activer la synthèse."
    : selectedPdfNames.length === 0
      ? "Sélectionnez au moins un document RC ou descriptif."
      : provider === "gemini" && !apiKey.trim()
        ? "Ajoutez une clé Gemini pour utiliser ce moteur."
        : "Prêt à générer les livrables Markdown.";
  const enrichmentHint = !activeDossier
    ? "Ouvrez un dossier pour activer l'enrichissement."
    : !selection.bordereauName
      ? "Choisissez un bordereau Excel."
      : selection.descriptifNames.length === 0
        ? "Sélectionnez au moins un descriptif."
        : "Prêt à produire les exports Excel, CSV et TXT.";

  return (
    <div className="min-h-screen">
      <div className="flex min-h-screen w-full flex-col gap-4 px-4 py-4 sm:px-6 lg:px-8">
        <header className="hero-sheen shell-card rounded-lg px-5 py-5">
          <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <Button asChild variant="secondary" size="sm">
                  <Link href="/">Tous les projets</Link>
                </Button>
                <Badge variant="outline" className="bg-background/80">
                  Projet
                </Badge>
                <Badge variant={backendHealthy ? "success" : "destructive"}>
                  {backendHealthy ? "Backend prêt" : "Backend indisponible"}
                </Badge>
                {activeDossier ? (
                  <Badge variant="outline">ID {compactId(activeDossier.dossier_id)}</Badge>
                ) : null}
                {liveJobs.length > 0 ? (
                  <Badge variant="warning">
                    {liveJobs.length} actif{liveJobs.length > 1 ? "s" : ""}
                  </Badge>
                ) : null}
                {loadingDossier ? <Badge variant="outline">Chargement</Badge> : null}
              </div>
              <div className="space-y-1">
                <h1 className="font-display text-2xl font-semibold tracking-normal text-balance md:text-3xl">
                  {pageTitle}
                </h1>
                <p className="text-sm text-muted-foreground">
                  {loadingDossier
                    ? "Chargement du projet..."
                    : activeDossier
                      ? `${activeDossier.file_count} fichiers · ${activeDossier.bundle.pdf_files.length} PDF/DOCX · ${activeDossier.bundle.excel_files.length} Excel`
                      : "Ouvrez un projet pour gérer ses fichiers et traitements."}
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {activeDossier ? (
                <>
                  <Badge variant="outline">
                    {selectedPdfNames.length} doc{selectedPdfNames.length > 1 ? "s" : ""}
                  </Badge>
                  <Badge variant="outline">
                    {selection.sheetNames.length} feuille{selection.sheetNames.length > 1 ? "s" : ""}
                  </Badge>
                  <Badge variant="outline">{jobs.length} job{jobs.length > 1 ? "s" : ""}</Badge>
                </>
              ) : null}
            </div>
          </div>
        </header>

        {feedback?.tone === "error" ? (
          <div className="rounded-lg border border-destructive/20 bg-[hsl(var(--destructive)/0.08)] px-4 py-3 text-sm">
            {feedback.message}
          </div>
        ) : null}

        <div className="grid flex-1 gap-4 xl:grid-cols-[320px_minmax(0,1fr)] 2xl:grid-cols-[360px_minmax(0,1fr)]">
          <div className="space-y-4">
            <Card>
              <CardHeader>
                <div className="space-y-2">
                  <p className="text-xs font-medium uppercase tracking-normal text-muted-foreground">
                    Traitements
                  </p>
                  <CardTitle>Actions</CardTitle>
                  <CardDescription>Lancez seulement ce dont vous avez besoin.</CardDescription>
                </div>
              </CardHeader>
              <CardContent className="space-y-4">
                <div className="grid gap-3 sm:grid-cols-[minmax(0,140px)_minmax(0,1fr)]">
                  <div className="space-y-2">
                    <Label>Moteur</Label>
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
                    <div className="rounded-lg border border-border bg-secondary/25 px-3 py-2 text-sm text-muted-foreground">
                      Le mode local ne demande pas de clé.
                    </div>
                  )}
                </div>

                <ActionLaunchCard
                  title="Synthèse"
                  description={synthesisHint}
                  buttonLabel={submittingSynthesis ? "Envoi..." : "Lancer"}
                  disabled={!synthesisReady || submittingSynthesis}
                  onClick={() => void handleSynthesisSubmit()}
                  busy={submittingSynthesis}
                  icon={<Sparkles className="h-4 w-4" />}
                />

                <ActionLaunchCard
                  title="Enrichissement"
                  description={enrichmentHint}
                  buttonLabel={submittingEnrichment ? "Envoi..." : "Lancer"}
                  disabled={!enrichmentReady || submittingEnrichment}
                  onClick={() => void handleEnrichmentSubmit()}
                  busy={submittingEnrichment}
                  icon={<Bot className="h-4 w-4" />}
                />

                <ActionLaunchCard
                  title="Tout relancer"
                  description="Relance tous les traitements prêts avec la configuration actuelle."
                  buttonLabel={rerunningAll ? "Relance..." : "Relancer"}
                  disabled={!rerunReady || rerunningAll}
                  onClick={() => void handleRerunEverything()}
                  busy={rerunningAll}
                  icon={<RefreshCw className="h-4 w-4" />}
                />

                <Separator />

                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-3">
                    <h3 className="text-sm font-medium text-foreground">Jobs actifs</h3>
                    <Badge variant={liveJobs.length > 0 ? "warning" : "outline"}>
                      {liveJobs.length > 0 ? `${liveJobs.length} actif${liveJobs.length > 1 ? "s" : ""}` : "Aucun"}
                    </Badge>
                  </div>
                  {liveJobs.length > 0 ? (
                    <div className="space-y-2">
                      {liveJobs.map((job) => (
                        <div
                          key={job.job_id}
                          className="rounded-lg border border-border bg-secondary/30 px-3 py-3"
                        >
                          <div className="flex items-start justify-between gap-3">
                            <div>
                              <p className="text-sm font-medium text-foreground">
                                {job.job_type} · {compactId(job.job_id)}
                              </p>
                              <p className="mt-1 text-xs text-muted-foreground">
                                {formatDate(job.updated_at)}
                              </p>
                            </div>
                            <LoaderCircle className="h-4 w-4 animate-spin text-warning" />
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <EmptyMessage>Aucun job actif.</EmptyMessage>
                  )}
                </div>
              </CardContent>
            </Card>
          </div>

          <div className="space-y-4">
            <Card>
              <CardHeader>
                <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                  <div className="space-y-2">
                    <CardTitle>Sélections</CardTitle>
                    <CardDescription>Sources envoyées au backend.</CardDescription>
                  </div>
                  {activeDossier ? (
                    <div className="flex flex-wrap gap-2">
                      <Badge variant="outline">{selection.rcNames.length} RC</Badge>
                      <Badge variant="outline">
                        {selection.descriptifNames.length} descriptif{selection.descriptifNames.length > 1 ? "s" : ""}
                      </Badge>
                      <Badge variant="outline">
                        {selection.sheetNames.length} feuille{selection.sheetNames.length > 1 ? "s" : ""}
                      </Badge>
                    </div>
                  ) : null}
                </div>
              </CardHeader>
              <CardContent>
                {loadingDossier ? (
                  <EmptyMessage>
                    <span className="inline-flex items-center gap-2">
                      <LoaderCircle className="h-4 w-4 animate-spin" />
                      Chargement du dossier...
                    </span>
                  </EmptyMessage>
                ) : activeDossier ? (
                  <div className="grid gap-4 lg:grid-cols-2">
                    <SelectionBlock title="Documents RC" description="Pour l'identité projet.">
                      <ToggleList
                        options={activeDossier.bundle.pdf_files}
                        selected={selection.rcNames}
                        onToggle={(value) => toggleNamedSelection("rcNames", value)}
                      />
                    </SelectionBlock>

                    <SelectionBlock title="Descriptifs" description="Pour synthèse et enrichissement.">
                      <ToggleList
                        options={activeDossier.bundle.pdf_files}
                        selected={selection.descriptifNames}
                        onToggle={(value) => toggleNamedSelection("descriptifNames", value)}
                      />
                    </SelectionBlock>

                    <SelectionBlock title="Bordereau" description="Classeur et feuilles Excel.">
                      {activeDossier.workbooks.length > 0 ? (
                        <div className="space-y-3">
                          <Select value={selection.bordereauName} onValueChange={updateBordereau}>
                            <SelectTrigger>
                              <SelectValue placeholder="Choisir un bordereau" />
                            </SelectTrigger>
                            <SelectContent>
                              {activeDossier.workbooks.map((workbook) => (
                                <SelectItem key={workbook.file_name} value={workbook.file_name}>
                                  {workbook.file_name}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>

                          {selectedWorkbook?.read_error ? (
                            <p className="text-sm text-destructive">{selectedWorkbook.read_error}</p>
                          ) : (
                            <ToggleList
                              options={selectedWorkbook?.sheet_names ?? []}
                              selected={selection.sheetNames}
                              onToggle={(value) => toggleNamedSelection("sheetNames", value)}
                            />
                          )}
                        </div>
                      ) : (
                        <EmptyMessage>Aucun bordereau Excel détecté.</EmptyMessage>
                      )}
                    </SelectionBlock>

                    <SelectionBlock title="Fichiers" description="Vue compacte du dossier.">
                      <ScrollArea className="h-52 rounded-lg border border-border bg-background">
                        <div className="space-y-1.5 p-3">
                          {activeDossier.files.map((file) => (
                            <div
                              key={file.id}
                              className="flex items-start justify-between gap-3 rounded-lg border border-border bg-secondary/25 px-3 py-2.5"
                            >
                              <div className="min-w-0">
                                <p className="truncate text-sm font-medium text-foreground">
                                  {file.file_name}
                                </p>
                                <p className="mt-1 text-xs text-muted-foreground">
                                  {file.category} · {file.extension || "n/a"} ·{" "}
                                  {formatBytes(file.size_bytes)}
                                </p>
                              </div>
                              <div className="shrink-0">{iconForFile(file.file_name)}</div>
                            </div>
                          ))}
                        </div>
                      </ScrollArea>
                    </SelectionBlock>
                  </div>
                ) : (
                  <EmptyMessage>Ouvrez un projet pour afficher sa configuration.</EmptyMessage>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                  <div className="space-y-2">
                    <CardTitle>Résultats</CardTitle>
                    <CardDescription>Synthèse, produits, jobs et chat.</CardDescription>
                  </div>
                  <Button
                    variant="secondary"
                    size="sm"
                    onClick={() =>
                      activeDossier &&
                      void refreshJobsForDossier(activeDossier.dossier_id, { silent: false })
                    }
                    disabled={!activeDossier}
                  >
                    <RefreshCw className="h-4 w-4" />
                    Actualiser
                  </Button>
                </div>
              </CardHeader>
              <CardContent>
                {loadingDossier ? (
                  <EmptyMessage>
                    <span className="inline-flex items-center gap-2">
                      <LoaderCircle className="h-4 w-4 animate-spin" />
                      Chargement du dossier...
                    </span>
                  </EmptyMessage>
                ) : activeDossier ? (
                  <Tabs key={`${activeDossier.dossier_id}:${initialTab}`} defaultValue={initialTab} className="w-full">
                    <TabsList className="w-full justify-start overflow-x-auto">
                      <TabsTrigger value="synthesis">Synthèse</TabsTrigger>
                      <TabsTrigger value="enrichment">Produits</TabsTrigger>
                      <TabsTrigger value="history">Jobs</TabsTrigger>
                      <TabsTrigger value="chatbot">Chat</TabsTrigger>
                    </TabsList>

                    <TabsContent value="synthesis">
                      {latestSynthesisJob ? (
                        <div className="grid gap-4 xl:grid-cols-2">
                          <MarkdownCard
                            title="Identité du projet"
                            content={extractResultString(latestSynthesisJob, "identite_markdown")}
                            artifact={findArtifact(latestSynthesisJob.artifacts, "identite")}
                            meta={`Job ${compactId(latestSynthesisJob.job_id)} · ${formatDate(latestSynthesisJob.updated_at)}`}
                          />
                          <MarkdownCard
                            title="Synthèse détaillée"
                            content={extractResultString(latestSynthesisJob, "synthese_markdown")}
                            artifact={findArtifact(latestSynthesisJob.artifacts, "synthese")}
                            meta={`Moteur ${extractResultString(latestSynthesisJob, "provider_used") || provider}`}
                          />
                        </div>
                      ) : (
                        <EmptyMessage>Aucune synthèse disponible.</EmptyMessage>
                      )}
                    </TabsContent>

                    <TabsContent value="enrichment">
                      {latestEnrichmentJob ? (
                        <EnrichedProductsExplorer job={latestEnrichmentJob} />
                      ) : (
                        <EmptyMessage>Aucun enrichissement disponible.</EmptyMessage>
                      )}
                    </TabsContent>

                    <TabsContent value="history">
                      <div className="grid gap-4 xl:grid-cols-[320px_minmax(0,1fr)]">
                        <ScrollArea className="h-[32rem] rounded-lg border border-border bg-background">
                          <div className="space-y-2 p-3">
                            {jobs.length > 0 ? (
                              jobs.map((job) => (
                                <button
                                  key={job.job_id}
                                  type="button"
                                  onClick={() => {
                                    startTransition(() => {
                                      setSelectedJobId(job.job_id);
                                    });
                                    void ensureJobDetail(job.job_id);
                                  }}
                                  className={cn(
                                    "w-full rounded-lg border px-4 py-3 text-left transition-colors",
                                    selectedJobId === job.job_id
                                      ? "border-primary/20 bg-primary/5"
                                      : "border-border bg-background hover:bg-secondary/50",
                                  )}
                                >
                                  <div className="flex items-start justify-between gap-3">
                                    <div>
                                      <p className="text-sm font-medium text-foreground">
                                        {job.job_type} · {compactId(job.job_id)}
                                      </p>
                                      <p className="mt-1 text-xs text-muted-foreground">
                                        {formatDate(job.created_at)}
                                      </p>
                                    </div>
                                    {renderJobBadge(job.status)}
                                  </div>
                                  <div className="mt-2 flex flex-wrap gap-3 text-xs text-muted-foreground">
                                    <span>{job.artifacts.length} artifacts</span>
                                    <span>{job.error_message ? "avec erreur" : "sans erreur"}</span>
                                  </div>
                                </button>
                              ))
                            ) : (
                              <EmptyMessage>Aucun job enregistré.</EmptyMessage>
                            )}
                          </div>
                        </ScrollArea>

                        <div className="space-y-4">
                          {selectedJob ? (
                            <>
                              <Card className="border-border bg-secondary/30">
                                <CardHeader className="space-y-3">
                                  <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                                    <div>
                                      <CardTitle className="text-xl">
                                        {selectedJob.job_type} · {compactId(selectedJob.job_id)}
                                      </CardTitle>
                                      <CardDescription>
                                        Créé le {formatDate(selectedJob.created_at)} · mis à jour le{" "}
                                        {formatDate(selectedJob.updated_at)}
                                      </CardDescription>
                                    </div>
                                    {renderJobBadge(selectedJob.status)}
                                  </div>
                                </CardHeader>
                                <CardContent>
                                  <p className="text-sm leading-6 text-foreground">
                                    {selectedJob.error_message
                                      ? selectedJob.error_message
                                      : buildJobSummary(selectedJob)}
                                  </p>
                                </CardContent>
                              </Card>

                              <Card className="border-border bg-secondary/30">
                                <CardHeader>
                                  <CardTitle className="text-lg">Artifacts</CardTitle>
                                </CardHeader>
                                <CardContent>
                                  {selectedJob.artifacts.length > 0 ? (
                                    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                                      {selectedJob.artifacts.map((artifact) => (
                                        <div
                                          key={artifact.id}
                                          className="rounded-lg border border-border bg-background px-4 py-4"
                                        >
                                          <p className="text-sm font-medium text-foreground">
                                            {artifact.file_name}
                                          </p>
                                          <p className="mt-1 text-xs text-muted-foreground">
                                            {artifact.kind} · {formatBytes(artifact.size_bytes)}
                                          </p>
                                          <div className="mt-3">
                                            <ArtifactDownload artifact={artifact} />
                                          </div>
                                        </div>
                                      ))}
                                    </div>
                                  ) : (
                                    <EmptyMessage>Aucun artifact pour ce job.</EmptyMessage>
                                  )}
                                </CardContent>
                              </Card>

                              <Card className="border-border bg-secondary/30">
                                <CardHeader>
                                  <CardTitle className="text-lg">Aperçu résultat</CardTitle>
                                </CardHeader>
                                <CardContent>
                                  {selectedJob.job_type === "synthesis" ? (
                                    <div className="prose-panel rounded-lg border border-border bg-background p-5">
                                      <ReactMarkdown remarkPlugins={[remarkGfm]}>
                                        {extractResultString(selectedJob, "identite_markdown") ||
                                          extractResultString(selectedJob, "synthese_markdown") ||
                                          "Aucun aperçu."}
                                      </ReactMarkdown>
                                    </div>
                                  ) : selectedJob.job_type === "enrichment" ? (
                                    <PreviewTable rows={extractPreviewRows(selectedJob).slice(0, 8)} />
                                  ) : (
                                    <EmptyMessage>Aucun aperçu détaillé disponible.</EmptyMessage>
                                  )}
                                </CardContent>
                              </Card>
                            </>
                          ) : (
                            <EmptyMessage>Sélectionnez un job.</EmptyMessage>
                          )}
                        </div>
                      </div>
                    </TabsContent>

                    <TabsContent value="chatbot">
                      <ChatbotSection dossierId={activeDossier.dossier_id} apiKey={apiKey} />
                    </TabsContent>
                  </Tabs>
                ) : (
                  <EmptyMessage>Ouvrez un projet pour afficher les résultats.</EmptyMessage>
                )}
              </CardContent>
            </Card>
          </div>
        </div>
      </div>
    </div>
  );
}

function ChatbotSection({
  dossierId,
  apiKey,
}: {
  dossierId: string | undefined;
  apiKey: string;
}) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [contextUsed, setContextUsed] = useState<boolean | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, loading]);

  // Reset chat when dossier changes
  useEffect(() => {
    setMessages([]);
    setContextUsed(null);
  }, [dossierId]);

  async function sendMessage() {
    const text = input.trim();
    if (!text || loading) return;

    if (!dossierId) {
      toast.error("Ouvrez un dossier avant d'utiliser le chatbot.");
      return;
    }
    if (!apiKey.trim()) {
      toast.error("Ajoutez une clé Gemini dans le panneau Actions pour utiliser le chatbot.");
      return;
    }

    const userMessage: ChatMessage = { role: "user", content: text };
    setMessages((prev) => [...prev, userMessage]);
    setInput("");
    setLoading(true);

    try {
      const response = await chatDossier(dossierId, {
        message: text,
        api_key: apiKey,
        history: messages,
      });
      setMessages((prev) => [
        ...prev,
        { role: "model", content: response.reply },
      ]);
      setContextUsed(response.context_used);
    } catch (error) {
      const msg = error instanceof Error ? error.message : "Erreur inconnue";
      setMessages((prev) => [
        ...prev,
        {
          role: "model",
          content: `⚠️ Erreur : ${msg}`,
        },
      ]);
      toast.error(msg);
    } finally {
      setLoading(false);
    }
  }

  const hasContext = contextUsed === true;
  const noContext = contextUsed === false;

  return (
    <div className="flex flex-col gap-4">
      {/* Header */}
      <div className="flex items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary/10">
            <Bot className="h-4 w-4 text-primary" />
          </div>
          <div>
            <p className="text-sm font-semibold text-foreground">Chat dossier</p>
            <p className="text-xs text-muted-foreground">
              {!dossierId
                ? "Ouvrez un projet"
                : hasContext
                  ? "Contexte prêt"
                  : noContext
                    ? "Lancez une synthèse"
                    : "Posez une question"}
            </p>
          </div>
        </div>
        {messages.length > 0 && (
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setMessages([]);
              setContextUsed(null);
            }}
          >
            Réinitialiser
          </Button>
        )}
      </div>

      {/* Chat messages */}
      <ScrollArea className="h-[28rem] rounded-lg border border-border bg-background">
        <div className="flex flex-col gap-3 p-4">
          {messages.length === 0 ? (
            <div className="flex flex-col items-center justify-center gap-3 py-10 text-center">
              <div className="flex h-12 w-12 items-center justify-center rounded-lg bg-primary/10">
                <Bot className="h-6 w-6 text-primary" />
              </div>
              <div className="space-y-1">
                <p className="font-medium text-foreground">Chat dossier</p>
                <p className="max-w-xs text-sm text-muted-foreground">
                  {!dossierId
                    ? "Ouvrez un projet."
                    : !apiKey.trim()
                      ? "Ajoutez une clé Gemini."
                      : "Posez une question sur le dossier."}
                </p>
              </div>
            </div>
          ) : (
            messages.map((msg, idx) => (
              <div
                key={idx}
                className={cn(
                  "flex gap-3",
                  msg.role === "user" ? "justify-end" : "justify-start",
                )}
              >
                {msg.role === "model" && (
                  <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10">
                    <Bot className="h-3.5 w-3.5 text-primary" />
                  </div>
                )}
                <div
                  className={cn(
                    "max-w-[78%] rounded-lg px-4 py-3 text-sm leading-6",
                    msg.role === "user"
                      ? "bg-primary text-primary-foreground"
                      : "border border-border bg-secondary/50 text-foreground",
                  )}
                >
                  {msg.role === "model" ? (
                    <ReactMarkdown remarkPlugins={[remarkGfm]} className="prose-sm">
                      {msg.content}
                    </ReactMarkdown>
                  ) : (
                    msg.content
                  )}
                </div>
              </div>
            ))
          )}
          {loading && (
            <div className="flex items-center gap-3">
              <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10">
                <Bot className="h-3.5 w-3.5 text-primary" />
              </div>
              <div className="flex items-center gap-1.5 rounded-lg border border-border bg-secondary/50 px-4 py-3">
                <span className="h-2 w-2 animate-bounce rounded-full bg-primary/60 [animation-delay:-0.3s]" />
                <span className="h-2 w-2 animate-bounce rounded-full bg-primary/60 [animation-delay:-0.15s]" />
                <span className="h-2 w-2 animate-bounce rounded-full bg-primary/60" />
              </div>
            </div>
          )}
          <div ref={bottomRef} />
        </div>
      </ScrollArea>

      {/* Input */}
      <div className="flex gap-2">
        <Input
          id="chatbot-input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void sendMessage();
            }
          }}
          placeholder={
            !dossierId
              ? "Ouvrez un dossier…"
              : !apiKey.trim()
                ? "Clé Gemini requise…"
                : "Votre question sur le dossier…"
          }
          disabled={loading || !dossierId || !apiKey.trim()}
          className="flex-1"
          autoComplete="off"
        />
        <Button
          id="chatbot-send"
          onClick={() => void sendMessage()}
          disabled={loading || !input.trim() || !dossierId || !apiKey.trim()}
          size="icon"
        >
          {loading ? (
            <LoaderCircle className="h-4 w-4 animate-spin" />
          ) : (
            <Send className="h-4 w-4" />
          )}
        </Button>
      </div>
    </div>
  );
}

function SelectionBlock({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children: ReactNode;
}) {
  return (
    <div className="space-y-3 rounded-lg border border-border bg-secondary/30 p-4">
      <div className="space-y-1">
        <h3 className="text-sm font-medium text-foreground">{title}</h3>
        <p className="text-sm leading-5 text-muted-foreground">{description}</p>
      </div>
      {children}
    </div>
  );
}

function ToggleList({
  options,
  selected,
  onToggle,
}: {
  options: string[];
  selected: string[];
  onToggle: (value: string) => void;
}) {
  if (options.length === 0) {
    return <EmptyMessage>Aucune option disponible.</EmptyMessage>;
  }

  return (
    <div className="space-y-1.5">
      {options.map((option) => {
        const active = selected.includes(option);
        return (
          <button
            key={option}
            type="button"
            className={cn(
              "flex w-full items-start gap-3 rounded-lg border px-3 py-2.5 text-left transition-colors",
              active
                ? "border-primary/20 bg-primary/5"
                : "border-border bg-background hover:bg-secondary/60",
            )}
            onClick={() => onToggle(option)}
            title={option}
          >
            <span
              className={cn(
                "mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-sm border",
                active
                  ? "border-primary bg-primary text-primary-foreground"
                  : "border-border bg-background text-transparent",
              )}
            >
              <Check className="h-3 w-3" />
            </span>
            <span className="min-w-0 flex-1 break-all text-sm leading-5 text-foreground">
              {option}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function ActionLaunchCard({
  title,
  description,
  buttonLabel,
  disabled,
  onClick,
  busy,
  icon,
}: {
  title: string;
  description: string;
  buttonLabel: string;
  disabled: boolean;
  onClick: () => void;
  busy: boolean;
  icon: ReactNode;
}) {
  return (
    <div className="rounded-lg border border-border bg-secondary/30 p-3.5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="flex min-w-0 gap-3">
          <div className="rounded-lg bg-background p-2 text-muted-foreground">{icon}</div>
          <div className="min-w-0">
            <h3 className="text-sm font-medium text-foreground">{title}</h3>
            <p className="mt-1 text-sm leading-5 text-muted-foreground">{description}</p>
          </div>
        </div>
        <Button onClick={onClick} disabled={disabled} size="sm">
          {busy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : null}
          {buttonLabel}
        </Button>
      </div>
    </div>
  );
}

function MarkdownCard({
  title,
  content,
  artifact,
  meta,
}: {
  title: string;
  content: string;
  artifact: ArtifactResponse | null;
  meta: string;
}) {
  return (
    <Card className="border-border bg-secondary/30">
      <CardHeader className="space-y-3">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <CardTitle className="text-xl">{title}</CardTitle>
            <CardDescription>{meta}</CardDescription>
          </div>
          {artifact ? <ArtifactDownload artifact={artifact} /> : null}
        </div>
      </CardHeader>
      <CardContent>
        <div className="prose-panel rounded-lg border border-border bg-background p-5">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>
            {content || "Aucun contenu disponible."}
          </ReactMarkdown>
        </div>
      </CardContent>
    </Card>
  );
}

function EnrichedProductsExplorer({ job }: { job: JobStatusResponse }) {
  const [data, setData] = useState<EnrichedProductsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [searchInput, setSearchInput] = useState("");
  const [search, setSearch] = useState("");
  const [sheetName, setSheetName] = useState("all");
  const [chapter, setChapter] = useState("all");
  const [subchapter, setSubchapter] = useState("all");
  const [matchedPdf, setMatchedPdf] = useState("all");
  const [brand, setBrand] = useState("all");
  const [offset, setOffset] = useState(0);
  const pageSize = 200;

  useEffect(() => {
    setData(null);
    setSearchInput("");
    setSearch("");
    setSheetName("all");
    setChapter("all");
    setSubchapter("all");
    setMatchedPdf("all");
    setBrand("all");
    setOffset(0);
  }, [job.job_id]);

  useEffect(() => {
    let cancelled = false;
    async function run() {
      setLoading(true);
      try {
        const result = await getEnrichedProducts(job.job_id, {
          search,
          sheet_name: sheetName === "all" ? undefined : sheetName,
          chapter: chapter === "all" ? undefined : chapter,
          subchapter: subchapter === "all" ? undefined : subchapter,
          matched_pdf: matchedPdf === "all" ? undefined : matchedPdf,
          brand: brand === "all" ? undefined : brand,
          offset,
          limit: pageSize,
        });
        if (!cancelled) {
          setData(result);
        }
      } catch (error) {
        if (!cancelled) {
          toast.error(`Impossible de charger les produits enrichis : ${readErrorMessage(error)}`);
        }
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }
    void run();
    return () => {
      cancelled = true;
    };
  }, [job.job_id, search, sheetName, chapter, subchapter, matchedPdf, brand, offset]);

  function resetFilters() {
    setSearchInput("");
    setSearch("");
    setSheetName("all");
    setChapter("all");
    setSubchapter("all");
    setMatchedPdf("all");
    setBrand("all");
    setOffset(0);
  }

  const from = data ? Math.min(data.offset + 1, data.filtered_rows || 1) : 0;
  const to = data ? Math.min(data.offset + data.rows.length, data.filtered_rows) : 0;
  const canPrev = (data?.offset ?? 0) > 0;
  const canNext = !!data && data.offset + data.limit < data.filtered_rows;

  return (
    <Card className="border-border bg-secondary/30">
      <CardHeader className="space-y-3">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <CardTitle className="text-xl">Catalogue produits enrichis</CardTitle>
            <CardDescription>
              {data
                ? `${data.filtered_rows} résultat(s) filtré(s) sur ${data.total_rows} ligne(s) enrichie(s).`
                : "Chargement des produits enrichis..."}
            </CardDescription>
          </div>
          <div className="flex flex-wrap gap-2">
            {job.artifacts.map((artifact) => (
              <ArtifactDownload key={artifact.id} artifact={artifact} />
            ))}
          </div>
        </div>

        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          <Input
            value={searchInput}
            placeholder="Recherche produit, code, PDF..."
            onChange={(event) => setSearchInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                setOffset(0);
                setSearch(searchInput.trim());
              }
            }}
          />
          <Select
            value={sheetName}
            onValueChange={(value) => {
              setOffset(0);
              setSheetName(value);
            }}
          >
            <SelectTrigger>
              <SelectValue placeholder="Feuille" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Toutes les feuilles</SelectItem>
              {(data?.available_filters.sheet_name ?? []).map((value) => (
                <SelectItem key={value} value={value}>
                  {value}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={chapter}
            onValueChange={(value) => {
              setOffset(0);
              setChapter(value);
            }}
          >
            <SelectTrigger>
              <SelectValue placeholder="Chapitre" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Tous les chapitres</SelectItem>
              {(data?.available_filters.chapter ?? []).map((value) => (
                <SelectItem key={value} value={value}>
                  {value}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={subchapter}
            onValueChange={(value) => {
              setOffset(0);
              setSubchapter(value);
            }}
          >
            <SelectTrigger>
              <SelectValue placeholder="Sous-chapitre" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Tous les sous-chapitres</SelectItem>
              {(data?.available_filters.subchapter ?? []).map((value) => (
                <SelectItem key={value} value={value}>
                  {value}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={matchedPdf}
            onValueChange={(value) => {
              setOffset(0);
              setMatchedPdf(value);
            }}
          >
            <SelectTrigger>
              <SelectValue placeholder="PDF source" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Tous les PDF</SelectItem>
              {(data?.available_filters.matched_pdf ?? []).map((value) => (
                <SelectItem key={value} value={value}>
                  {value}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            value={brand}
            onValueChange={(value) => {
              setOffset(0);
              setBrand(value);
            }}
          >
            <SelectTrigger>
              <SelectValue placeholder="Marque" />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">Toutes les marques</SelectItem>
              {(data?.available_filters.brand ?? []).map((value) => (
                <SelectItem key={value} value={value}>
                  {value}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => {
              setOffset(0);
              setSearch(searchInput.trim());
            }}
            disabled={loading}
          >
            Rechercher
          </Button>
          <Button variant="outline" size="sm" onClick={resetFilters} disabled={loading}>
            Réinitialiser
          </Button>
          <span className="text-xs text-muted-foreground">
            {data ? `Affichage ${from}-${to}` : "Chargement..."}
          </span>
          {loading ? <LoaderCircle className="h-4 w-4 animate-spin text-muted-foreground" /> : null}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <PreviewTable rows={data?.rows ?? []} />
        <div className="flex items-center justify-end gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={!canPrev || loading}
            onClick={() => setOffset((current) => Math.max(0, current - pageSize))}
          >
            Précédent
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={!canNext || loading}
            onClick={() => setOffset((current) => current + pageSize)}
          >
            Suivant
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function PreviewTable({ rows }: { rows: Record<string, unknown>[] }) {
  if (rows.length === 0) {
    return <EmptyMessage>Aucune ligne d'aperçu disponible.</EmptyMessage>;
  }

  const columns = unique(rows.flatMap((row) => Object.keys(row)));
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-background">
      <ScrollArea className="w-full">
        <table className="min-w-[1500px] table-fixed text-sm">
          <thead className="bg-secondary/70 text-xs uppercase tracking-normal text-muted-foreground">
            <tr>
              {columns.map((column) => (
                <th
                  key={column}
                  className={cn(
                    "px-4 py-3 text-left font-medium",
                    previewColumnWidthClass(column),
                  )}
                >
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, index) => (
              <tr key={`${index}-${columns[0] ?? "row"}`} className="border-t border-border">
                {columns.map((column) => {
                  const value = formatCell(row[column]);
                  return (
                    <td
                      key={`${index}-${column}`}
                      className={cn(
                        "px-4 py-3 align-top text-foreground",
                        previewColumnWidthClass(column),
                      )}
                    >
                      <div
                        title={value}
                        className={cn(
                          "break-words text-[13px] leading-6 text-foreground",
                          previewCellClass(column),
                        )}
                        style={previewCellStyle(column)}
                      >
                        {value}
                      </div>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </ScrollArea>
    </div>
  );
}

function ArtifactDownload({ artifact }: { artifact: ArtifactResponse }) {
  return (
    <Button asChild variant="secondary" size="sm" className="justify-between">
      <a href={buildArtifactUrl(artifact.id)} title={artifact.file_name}>
        Télécharger
        <ArrowUpRight className="ml-2 h-4 w-4" />
      </a>
    </Button>
  );
}

function EmptyMessage({ children }: { children: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-border bg-secondary/25 px-4 py-4 text-sm leading-5 text-muted-foreground">
      {children}
    </div>
  );
}

function renderJobBadge(status: string | null | undefined) {
  const normalized = (status ?? "unknown").toLowerCase();
  if (normalized === "succeeded") {
    return <Badge variant="success">succeeded</Badge>;
  }
  if (normalized === "failed") {
    return <Badge variant="destructive">failed</Badge>;
  }
  if (normalized === "queued" || normalized === "running") {
    return <Badge variant="warning">{normalized}</Badge>;
  }
  return <Badge variant="outline">{normalized}</Badge>;
}

function extractResultString(job: JobStatusResponse, key: string) {
  const value = job.result?.[key];
  return typeof value === "string" ? value : "";
}

function extractPreviewRows(job: JobStatusResponse) {
  const preview = job.result?.preview;
  if (!Array.isArray(preview)) {
    return [] as Record<string, unknown>[];
  }
  return preview.filter(
    (item): item is Record<string, unknown> =>
      !!item && typeof item === "object" && !Array.isArray(item),
  );
}

function createSelectionState(dossier: DossierDetailResponse): SelectionState {
  const defaultRc = unique(dossier.recommended_rc_names);
  const defaultDescriptif = unique(dossier.recommended_descriptif_names);
  const fallbackPdf = unique(dossier.bundle.pdf_files);
  const bordereauName =
    dossier.recommended_bordereau_name ?? dossier.workbooks[0]?.file_name ?? "";
  const workbook =
    dossier.workbooks.find((item) => item.file_name === bordereauName) ??
    dossier.workbooks[0] ??
    null;

  return {
    rcNames: defaultRc.length > 0 ? defaultRc : fallbackPdf.slice(0, 1),
    descriptifNames: defaultDescriptif.length > 0 ? defaultDescriptif : fallbackPdf,
    bordereauName,
    sheetNames: workbook?.default_selected_sheets ?? [],
  };
}

function findLatestJobId(jobs: JobListItemResponse[], jobType: string) {
  return jobs.find((job) => job.job_type === jobType && job.status === "succeeded")?.job_id ?? null;
}

function deriveDossierTitle(dossier: DossierDetailResponse) {
  if (dossier.display_name?.trim()) {
    return dossier.display_name.trim();
  }
  const firstCandidate =
    dossier.recommended_rc_names[0] ??
    dossier.recommended_descriptif_names[0] ??
    dossier.bundle.pdf_files[0] ??
    dossier.bundle.excel_files[0] ??
    dossier.dossier_id;
  return prettifyStem(firstCandidate);
}

function prettifyStem(value: string) {
  return value.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").trim();
}

function compactId(value: string) {
  return value.slice(0, 8);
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

function iconForFile(fileName: string) {
  const lower = fileName.toLowerCase();
  if (lower.endsWith(".zip")) {
    return <FileArchive className="h-4 w-4 text-primary" />;
  }
  if (lower.endsWith(".xls") || lower.endsWith(".xlsx") || lower.endsWith(".xlsm")) {
    return <FileSpreadsheet className="h-4 w-4 text-accent" />;
  }
  return <FileText className="h-4 w-4 text-primary" />;
}

function findArtifact(artifacts: ArtifactResponse[], kind: string) {
  return artifacts.find((artifact) => artifact.kind === kind) ?? null;
}

function unique<T>(values: T[]) {
  return Array.from(new Set(values));
}

function buildJobSummary(job: JobStatusResponse) {
  if (job.job_type === "synthesis") {
    const provider = extractResultString(job, "provider_used");
    return provider
      ? `Synthèse disponible avec livrables Markdown. Moteur utilisé : ${provider}.`
      : "Synthèse disponible avec livrables Markdown téléchargeables.";
  }
  if (job.job_type === "enrichment") {
    return `Enrichissement terminé avec ${extractPreviewRows(job).length} lignes visibles dans l'aperçu.`;
  }
  return "Job terminé.";
}

function readErrorMessage(error: unknown) {
  if (error instanceof Error) {
    return error.message;
  }
  return "Erreur inconnue";
}

function formatCell(value: unknown) {
  if (value === null || value === undefined || value === "") {
    return "—";
  }
  if (typeof value === "number") {
    return Number.isInteger(value) ? String(value) : value.toFixed(2);
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (typeof value === "object") {
    return JSON.stringify(value);
  }
  return String(value);
}

function previewColumnWidthClass(column: string) {
  const normalized = column.toLowerCase();
  if (normalized === "matched_excerpt") {
    return "w-[26rem] min-w-[26rem]";
  }
  if (normalized === "specs") {
    return "w-[18rem] min-w-[18rem]";
  }
  if (normalized === "matched_pdf") {
    return "w-[14rem] min-w-[14rem]";
  }
  if (normalized === "product_name") {
    return "w-[11rem] min-w-[11rem]";
  }
  if (normalized === "chapter" || normalized === "subchapter") {
    return "w-[10rem] min-w-[10rem]";
  }
  if (normalized === "brand") {
    return "w-[8rem] min-w-[8rem]";
  }
  if (normalized === "code_article") {
    return "w-[8rem] min-w-[8rem]";
  }
  if (
    normalized === "sheet_name" ||
    normalized === "row_index" ||
    normalized === "unite" ||
    normalized === "quantite" ||
    normalized === "matched_page" ||
    normalized === "match_confidence"
  ) {
    return "w-[7rem] min-w-[7rem]";
  }
  return "w-[8rem] min-w-[8rem]";
}

function previewCellClass(column: string) {
  const normalized = column.toLowerCase();
  if (normalized === "matched_excerpt" || normalized === "specs") {
    return "text-muted-foreground";
  }
  if (
    normalized === "sheet_name" ||
    normalized === "row_index" ||
    normalized === "unite" ||
    normalized === "quantite" ||
    normalized === "matched_page" ||
    normalized === "match_confidence" ||
    normalized === "code_article"
  ) {
    return "whitespace-nowrap font-medium";
  }
  if (normalized === "matched_pdf") {
    return "text-muted-foreground";
  }
  return "";
}

function previewCellStyle(column: string): CSSProperties | undefined {
  const normalized = column.toLowerCase();
  if (normalized === "matched_excerpt") {
    return clampedPreviewStyle(8);
  }
  if (normalized === "specs") {
    return clampedPreviewStyle(6);
  }
  if (
    normalized === "matched_pdf" ||
    normalized === "product_name" ||
    normalized === "chapter" ||
    normalized === "subchapter" ||
    normalized === "brand"
  ) {
    return clampedPreviewStyle(4);
  }
  return undefined;
}

function clampedPreviewStyle(lines: number): CSSProperties {
  return {
    display: "-webkit-box",
    overflow: "hidden",
    WebkitBoxOrient: "vertical",
    WebkitLineClamp: lines,
  };
}
