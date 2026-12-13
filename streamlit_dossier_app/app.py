from __future__ import annotations

import os
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import streamlit as st

CHATBOT_IMPORT_ERROR: str | None = None
try:
    from langchain_google_genai import ChatGoogleGenerativeAI
    from langchain_chroma import Chroma
    from langchain_text_splitters import RecursiveCharacterTextSplitter
    from langchain_community.document_loaders import PyPDFLoader
    from langchain.chains import ConversationalRetrievalChain
    from langchain_core.messages import HumanMessage, AIMessage
    from sentence_transformers import SentenceTransformer
except Exception as exc:
    CHATBOT_IMPORT_ERROR = str(exc)
    ChatGoogleGenerativeAI = None
    Chroma = None
    RecursiveCharacterTextSplitter = None
    PyPDFLoader = None
    ConversationalRetrievalChain = None
    HumanMessage = None
    AIMessage = None
    SentenceTransformer = None

from app_core.backend_client import (
    BackendApiError,
    create_enrichment_job,
    create_synthesis_job,
    download_artifact,
    upload_dossier,
    wait_for_job,
)
from app_core.pipeline import (
    default_sheet_selection,
    detect_bundle,
    list_workbook_sheet_names,
    save_uploaded_files,
)

APP_ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = APP_ROOT / ".workspace"
WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)


class LocalSentenceTransformerEmbeddings:
    def __init__(self, model_name: str):
        if SentenceTransformer is None:
            raise RuntimeError("Le module sentence-transformers n'est pas installe.")
        self.model = SentenceTransformer(model_name)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors = self.model.encode(list(texts), convert_to_numpy=True, normalize_embeddings=True)
        return vectors.tolist()

    def embed_query(self, text: str) -> list[float]:
        vector = self.model.encode(text, convert_to_numpy=True, normalize_embeddings=True)
        return vector.tolist()


def _upload_signature(uploaded_files: list[object]) -> tuple[tuple[str, int], ...]:
    return tuple((file.name, file.size) for file in uploaded_files)


def _path_by_name(paths: list[Path]) -> dict[str, Path]:
    return {path.name: path for path in paths}


def _artifact_payload(artifact: dict[str, object]) -> tuple[bytes, str]:
    artifact_id = str(artifact.get("id") or "")
    if not artifact_id:
        raise BackendApiError("Artifact invalide: id manquant.")

    cache = st.session_state.setdefault("artifact_cache", {})
    cached = cache.get(artifact_id)
    if cached is None:
        data, mime = download_artifact(artifact_id)
        cached = {"data": data, "mime_type": mime}
        cache[artifact_id] = cached
    return cached["data"], str(artifact.get("mime_type") or cached["mime_type"])


def _artifact_text(artifact: dict[str, object]) -> str:
    data, _ = _artifact_payload(artifact)
    return data.decode("utf-8", errors="replace")


def _render_artifact_download_button(label: str, artifact: dict[str, object]) -> None:
    data, mime = _artifact_payload(artifact)
    st.download_button(
        label=label,
        data=data,
        file_name=str(artifact.get("file_name") or "download.bin"),
        mime=mime,
        use_container_width=True,
    )


def _bundle_from_state() -> tuple[Path | None, object | None]:
    input_dir = st.session_state.get("input_dir")
    if not input_dir:
        return None, None
    bundle = detect_bundle(Path(input_dir))
    return Path(input_dir), bundle


def _chatbot_status() -> tuple[bool, str]:
    chatbot_enabled = str(os.environ.get("ENABLE_RAG_CHATBOT", "1")).strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    if not chatbot_enabled:
        return False, "Le chatbot RAG est desactive dans cet environnement (ENABLE_RAG_CHATBOT=0)."
    if CHATBOT_IMPORT_ERROR:
        return (
            False,
            "Le chatbot RAG est indisponible car ses dependances optionnelles ne sont pas installees.",
        )
    return True, ""


def _list_gemini_models(api_key: str) -> list[dict[str, object]]:
    url = "https://generativelanguage.googleapis.com/v1beta/models"
    request = urllib.request.Request(
        url=f"{url}?key={api_key}",
        headers={"Content-Type": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        message = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
        raise RuntimeError(message) from exc
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc
    parsed = json.loads(raw)
    models = parsed.get("models") or []
    return [model for model in models if isinstance(model, dict)]


def _pick_gemini_model(models: list[dict[str, object]]) -> str:
    candidates: list[str] = []
    for model in models:
        name = str(model.get("name") or "")
        methods = model.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        if not name.startswith("models/"):
            continue
        candidates.append(name)

    preferred_order = (
        "models/gemini-2.5-flash",
        "models/gemini-2.0-flash",
        "models/gemini-2.0-flash-lite",
        "models/gemini-1.5-flash",
        "models/gemini-1.5-flash-latest",
        "models/gemini-1.5-pro",
        "models/gemini-1.5-pro-latest",
    )
    for preferred in preferred_order:
        if preferred in candidates:
            return preferred

    flash_candidates = [name for name in candidates if "flash" in name]
    if flash_candidates:
        return sorted(flash_candidates)[0]
    if candidates:
        return sorted(candidates)[0]
    raise RuntimeError("Aucun modele Gemini compatible avec generateContent n'a ete trouve.")


def _get_cached_gemini_model(api_key: str) -> str:
    cache = st.session_state.get("gemini_models_cache") or {}
    if not isinstance(cache, dict):
        cache = {}
    cached = cache.get("selected_model")
    if isinstance(cached, str) and cached.startswith("models/"):
        return cached
    models = _list_gemini_models(api_key)
    selected = _pick_gemini_model(models)
    cache["selected_model"] = selected
    st.session_state["gemini_models_cache"] = cache
    return selected


def _call_gemini(api_key: str, model_name: str, prompt: str) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/{model_name}:generateContent"
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": prompt}],
            }
        ]
    }
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url=f"{url}?key={api_key}",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        message = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else str(exc)
        raise RuntimeError(message) from exc
    except Exception as exc:
        raise RuntimeError(str(exc)) from exc

    parsed = json.loads(raw)
    candidates = parsed.get("candidates") or []
    if not candidates:
        raise RuntimeError("Aucune reponse Gemini.")
    content = (candidates[0] or {}).get("content") or {}
    parts = content.get("parts") or []
    text_parts = [part.get("text", "") for part in parts if isinstance(part, dict)]
    return "\n".join(text_parts).strip()


def _call_gemini_with_retries(api_key: str, model_name: str, prompt: str, max_retries: int = 3) -> str:
    for attempt in range(max_retries):
        try:
            return _call_gemini(api_key, model_name, prompt)
        except RuntimeError as exc:
            message = str(exc)
            is_overload = "503" in message or "unavailable" in message.lower() or "overload" in message.lower()
            if is_overload and attempt < max_retries - 1:
                wait_time = (attempt + 1) * 2
                time.sleep(wait_time)
                continue
            raise
    return "Échec après plusieurs tentatives."


class ChatbotDCE:
    def __init__(self, api_key: str):
        if CHATBOT_IMPORT_ERROR:
            raise RuntimeError(
                "Dependances du chatbot RAG manquantes. "
                "Installe streamlit_dossier_app/requirements.txt pour activer le chatbot."
            )

        # Modèle d'embeddings (gratuit, local)
        self.embeddings = LocalSentenceTransformerEmbeddings(
            model_name="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        )
        
        # LLM (Gemini 2.5 Flash force)
        self.llm = ChatGoogleGenerativeAI(
            model="gemini-2.0-flash", # Note: 2.5 n'est pas encore dispo en API standard, on prend la plus recente
            google_api_key=api_key,
            temperature=0,
            convert_system_message_to_human=True
        )
        
        self.vectorstore = None
        self.chain = None
        
    def load_documents(self, file_paths: list[Path]):
        """Charge et indexe les fichiers PDF, Markdown et CSV pour le RAG"""
        from langchain_community.document_loaders import TextLoader
        import csv
        documents = []
        for file_path in file_paths:
            suffix = file_path.suffix.lower()
            if suffix == ".pdf":
                loader = PyPDFLoader(str(file_path))
                documents.extend(loader.load())
            elif suffix in {".md", ".txt"}:
                loader = TextLoader(str(file_path), autodetect_encoding=True)
                documents.extend(loader.load())
            elif suffix == ".csv":
                # Charger chaque ligne du CSV comme un document
                with open(file_path, encoding="utf-8") as f:
                    reader = csv.reader(f)
                    headers = next(reader, None)
                    for row in reader:
                        content = " | ".join(str(cell) for cell in row)
                        if headers:
                            meta = {"source": str(file_path), "headers": str(headers)}
                        else:
                            meta = {"source": str(file_path)}
                        documents.append(type("Doc", (), {"page_content": content, "metadata": meta})())
            # Ajouter d'autres types si besoin
        # Découpage intelligent (Chunking)
        text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=1000,
            chunk_overlap=200,
            separators=["\n\n", "\n", ".", " "]
        )
        chunks = text_splitter.split_documents(documents)
        # Création de la base vectorielle locale (Chroma)
        self.vectorstore = Chroma.from_documents(
            documents=chunks,
            embedding=self.embeddings,
            collection_name=f"dce_{int(time.time())}"
        )
        # Création de la chaîne de conversation
        self.chain = ConversationalRetrievalChain.from_llm(
            llm=self.llm,
            retriever=self.vectorstore.as_retriever(
                search_kwargs={"k": 6}  # Top 6 résultats
            ),
            return_source_documents=True,
            verbose=False
        )
    
    def ask(self, question: str, chat_history: list[tuple[str, str]]):
        """Pose une question au chatbot RAG"""
        if not self.chain:
            return {"answer": "Erreur: Le chatbot n'est pas initialise.", "sources": []}
            
        # Conversion de l'historique pour LangChain
        formatted_history = []
        for human, ai in chat_history:
            formatted_history.append(HumanMessage(content=human))
            formatted_history.append(AIMessage(content=ai))
            
        result = self.chain.invoke({
            "question": question,
            "chat_history": formatted_history
        })
        
        return {
            "answer": result["answer"],
            "sources": result["source_documents"]
        }


def main() -> None:
    st.set_page_config(page_title="Dossier Construction AI", layout="wide")
    st.title("Analyse Dossier Construction")
    st.caption(
        "Upload d'un dossier contenant RC, descriptif et bordereau. "
        "L'app genere des syntheses PDF et enrichit les produits (marque + specifications) depuis le descriptif."
    )

    with st.sidebar:
        st.subheader("Configuration")
        
        default_gemini = os.environ.get("GEMINI_API_KEY", "")
        api_key = st.text_input("Cle Gemini (Synthese & Extraction)", value=default_gemini, type="password")
        provider = st.selectbox("Moteur de synthese", options=["gemini", "local"], index=0)
        backend_url = os.environ.get("DOSSIER_BACKEND_URL", "http://127.0.0.1:8000")
        
        st.caption("Gemini est utilise pour la synthese et l'extraction.")
        st.caption(f"Backend API: {backend_url}")

    uploaded_files = st.file_uploader(
        "Televerser les fichiers du dossier ou un ZIP",
        type=["pdf", "xls", "xlsx", "xlsm", "zip"],
        accept_multiple_files=True,
    )

    if uploaded_files:
        signature = _upload_signature(uploaded_files)
        if st.session_state.get("upload_signature") != signature:
            input_dir = save_uploaded_files(uploaded_files, WORKSPACE_ROOT)
            st.session_state["upload_signature"] = signature
            st.session_state["input_dir"] = str(input_dir)
            for key in ("synthesis_outputs", "enrichment_outputs", "artifact_cache", "chatbot", "chat_history"):
                st.session_state.pop(key, None)

            try:
                dossier_payload = upload_dossier(uploaded_files)
                st.session_state["backend_dossier_id"] = dossier_payload["dossier_id"]
                st.session_state.pop("backend_error", None)
            except BackendApiError as exc:
                st.session_state.pop("backend_dossier_id", None)
                st.session_state["backend_error"] = str(exc)

    input_dir, bundle = _bundle_from_state()
    if not input_dir or not bundle:
        st.info("Televerse d'abord les fichiers du dossier pour activer les options.")
        return

    st.success(f"Dossier charge dans {input_dir}")
    backend_dossier_id = st.session_state.get("backend_dossier_id")
    backend_error = st.session_state.get("backend_error")
    if backend_dossier_id:
        st.caption(f"Backend dossier id: {backend_dossier_id}")
    elif backend_error:
        st.error(
            "Le backend n'est pas disponible. "
            "Lance run-backend-api.cmd et run-backend-worker.cmd, puis recharge les fichiers. "
            f"Detail: {backend_error}"
        )

    col1, col2, col3 = st.columns(3)
    col1.metric("PDF detectes", len(bundle.pdf_files))
    col2.metric("Excels detectes", len(bundle.excel_files))
    col3.metric("Fichiers totaux", len(bundle.all_files))

    pdf_map = _path_by_name(bundle.pdf_files)
    excel_map = _path_by_name(bundle.excel_files)

    st.subheader("Detection des pieces")
    detected_rc = [path.name for path in bundle.rc_candidates]
    detected_descriptif = [path.name for path in bundle.descriptif_candidates]
    detected_bordereau = bundle.bordereau_candidates[0].name if bundle.bordereau_candidates else None

    selected_rc_names = st.multiselect(
        "RC",
        options=list(pdf_map.keys()),
        default=detected_rc,
    )
    selected_descriptif_names = st.multiselect(
        "Descriptif / CCTP / pieces ecrites",
        options=list(pdf_map.keys()),
        default=detected_descriptif,
    )
    selected_bordereau_name = st.selectbox(
        "Bordereau Excel",
        options=list(excel_map.keys()),
        index=list(excel_map.keys()).index(detected_bordereau) if detected_bordereau in excel_map else 0 if excel_map else None,
    ) if excel_map else None

    selected_sheet_names: list[str] = []
    if selected_bordereau_name:
        sheet_names = list_workbook_sheet_names(excel_map[selected_bordereau_name])
        defaults = default_sheet_selection(sheet_names)
        selected_sheet_names = st.multiselect(
            "Feuilles bordereau a inclure",
            options=sheet_names,
            default=defaults,
            help="Laisser RECAP de cote si tu veux seulement les vraies feuilles produits.",
        )

    st.divider()

    synth_col, enrich_col, chat_col = st.columns(3)

    with synth_col:
        st.subheader("Rapport de synthese (pieces PDF)")
        if st.button("Generer synthese resumee + detaillee", use_container_width=True):
            selected_pdf_paths = [pdf_map[name] for name in dict.fromkeys(selected_rc_names + selected_descriptif_names) if name in pdf_map]
            if not selected_pdf_paths:
                st.error("Selectionne au moins un RC ou un descriptif.")
            elif not backend_dossier_id:
                st.error("Backend dossier non initialise. Recharge les fichiers une fois le backend actif.")
            elif provider == "gemini" and not api_key:
                st.error("Renseigne la cle Gemini pour lancer la synthese en mode gemini.")
            else:
                with st.spinner("Generation des syntheses en cours..."):
                    try:
                        queued = create_synthesis_job(
                            dossier_id=str(backend_dossier_id),
                            selected_pdf_names=[path.name for path in selected_pdf_paths],
                            provider=provider,
                            api_key=api_key if provider == "gemini" else None,
                        )
                        completed = wait_for_job(queued["job_id"])
                        if completed.get("status") != "succeeded":
                            st.error(str(completed.get("error_message") or "Echec du job de synthese."))
                        else:
                            result = completed.get("result") or {}
                            artifacts = {
                                str(item.get("kind")): item
                                for item in completed.get("artifacts") or []
                                if isinstance(item, dict)
                            }
                            st.session_state["synthesis_outputs"] = {
                                "job_id": completed.get("job_id"),
                                "provider_used": result.get("provider_used", provider),
                                "identite_markdown": result.get("identite_markdown", ""),
                                "synthese_markdown": result.get("synthese_markdown", ""),
                                "identite_artifact": artifacts.get("identite"),
                                "synthese_artifact": artifacts.get("synthese"),
                            }
                    except BackendApiError as exc:
                        st.error(str(exc))
                    except Exception as exc:
                        st.error(str(exc))

    with enrich_col:
        st.subheader("Enrichissement produits (marque & specifications)")
        if st.button("Extraire et enrichir depuis le descriptif", use_container_width=True):
            if not selected_bordereau_name:
                st.error("Aucun bordereau Excel detecte.")
            elif not selected_descriptif_names:
                st.error("Selectionne au moins un descriptif PDF.")
            elif not backend_dossier_id:
                st.error("Backend dossier non initialise. Recharge les fichiers une fois le backend actif.")
            else:
                with st.spinner("Extraction puis enrichissement en cours..."):
                    try:
                        queued = create_enrichment_job(
                            dossier_id=str(backend_dossier_id),
                            bordereau_name=selected_bordereau_name,
                            selected_sheet_names=selected_sheet_names,
                            selected_descriptif_names=selected_descriptif_names,
                        )
                        completed = wait_for_job(queued["job_id"])
                        if completed.get("status") != "succeeded":
                            st.error(str(completed.get("error_message") or "Echec du job d'enrichissement."))
                        else:
                            result = completed.get("result") or {}
                            artifacts = {
                                str(item.get("kind")): item
                                for item in completed.get("artifacts") or []
                                if isinstance(item, dict)
                            }
                            st.session_state["enrichment_outputs"] = {
                                "job_id": completed.get("job_id"),
                                "preview": result.get("preview") or [],
                                "excel_artifact": artifacts.get("excel"),
                                "csv_artifact": artifacts.get("csv"),
                                "txt_artifact": artifacts.get("txt"),
                            }
                    except BackendApiError as exc:
                        st.error(str(exc))
                    except Exception as exc:
                        st.error(str(exc))

    with chat_col:
        st.subheader("🤖 Assistant RAG (Gemini 2.5)")
        chatbot_available, chatbot_message = _chatbot_status()
        if not chatbot_available:
            st.info(chatbot_message)
        else:
            selected_chat_pdfs = [
                pdf_map[name]
                for name in dict.fromkeys(selected_rc_names + selected_descriptif_names)
                if name in pdf_map
            ]

            if not selected_chat_pdfs:
                st.info("Selectionne des documents pour activer le chatbot.")
            else:
                if "chatbot" not in st.session_state:
                    if st.button("🚀 Initialiser le Chatbot", use_container_width=True):
                        if not api_key:
                            st.error("Veuillez renseigner votre cle Gemini dans la barre laterale.")
                        else:
                            with st.spinner("Indexation RAG en cours..."):
                                try:
                                    bot = ChatbotDCE(api_key)
                                    bot.load_documents(selected_chat_pdfs)
                                except Exception as exc:
                                    st.error(f"Initialisation chatbot impossible: {exc}")
                                else:
                                    st.session_state.chatbot = bot
                                    st.session_state.chat_history = []
                                    st.success("Chatbot prêt !")
                                    st.rerun()
                else:
                    # Interface de chat
                    if "chat_history" not in st.session_state:
                        st.session_state.chat_history = []

                    # Affichage historique
                    for role, content in st.session_state.chat_history:
                        with st.chat_message(role):
                            st.markdown(content)

                    if prompt := st.chat_input("Posez votre question technique..."):
                        st.session_state.chat_history.append(("user", prompt))
                        with st.chat_message("user"):
                            st.markdown(prompt)

                        with st.chat_message("assistant"):
                            with st.spinner("Analyse du dossier..."):
                                # On passe l'historique formatté pour LangChain
                                history_for_bot = []
                                for i in range(0, len(st.session_state.chat_history) - 1, 2):
                                    try:
                                        u = st.session_state.chat_history[i][1]
                                        a = st.session_state.chat_history[i + 1][1]
                                        history_for_bot.append((u, a))
                                    except IndexError:
                                        break

                                response = st.session_state.chatbot.ask(prompt, history_for_bot)
                                answer = response["answer"]
                                st.markdown(answer)

                                # Affichage des sources
                                with st.expander("📄 Sources (Traçabilité)"):
                                    for i, doc in enumerate(response["sources"], 1):
                                        st.write(
                                            f"**Source {i}:** {doc.metadata.get('source', 'N/A')} - "
                                            f"Page {doc.metadata.get('page', 'N/A')}"
                                        )
                                        st.caption(doc.page_content[:300] + "...")

                                st.session_state.chat_history.append(("assistant", answer))

    if "synthesis_outputs" in st.session_state:
        outputs = st.session_state["synthesis_outputs"]
        st.divider()
        st.subheader("Resultats du rapport de synthese")
        provider_used = outputs.get("provider_used")
        if provider_used == "local":
            st.info("Synthese generee avec le moteur local. Gemini etait indisponible ou son quota etait sature.")
        identite_artifact = outputs.get("identite_artifact")
        synthese_artifact = outputs.get("synthese_artifact")
        identite_content = outputs.get("identite_markdown") or ""
        synthese_content = outputs.get("synthese_markdown") or ""
        if not identite_content and isinstance(identite_artifact, dict):
            try:
                identite_content = _artifact_text(identite_artifact)
            except Exception as exc:
                identite_content = f"Erreur de lecture de l'artifact identite: {exc}"
        if not synthese_content and isinstance(synthese_artifact, dict):
            try:
                synthese_content = _artifact_text(synthese_artifact)
            except Exception as exc:
                synthese_content = f"Erreur de lecture de l'artifact synthese: {exc}"

        col_a, col_b = st.columns(2)
        with col_a:
            st.markdown("**Identite du projet**")
            st.code(identite_content, language="markdown")
            if isinstance(identite_artifact, dict):
                _render_artifact_download_button("Telecharger identite-projet.md", identite_artifact)
        with col_b:
            st.markdown("**Synthese detaillee**")
            st.code(synthese_content, language="markdown")
            if isinstance(synthese_artifact, dict):
                _render_artifact_download_button("Telecharger synthese-detaillee.md", synthese_artifact)

    if "enrichment_outputs" in st.session_state:
        outputs = st.session_state["enrichment_outputs"]
        st.divider()
        st.subheader("Resultats d'enrichissement produits")
        preview = outputs["preview"]
        if preview:
            st.dataframe(preview, use_container_width=True)
        if isinstance(outputs.get("excel_artifact"), dict):
            _render_artifact_download_button("Telecharger produits_enrichis.xlsx", outputs["excel_artifact"])
        if isinstance(outputs.get("csv_artifact"), dict):
            _render_artifact_download_button("Telecharger produits_enrichis.csv", outputs["csv_artifact"])
        if isinstance(outputs.get("txt_artifact"), dict):
            _render_artifact_download_button("Telecharger noms_produits.txt", outputs["txt_artifact"])


if __name__ == "__main__":
    main()
