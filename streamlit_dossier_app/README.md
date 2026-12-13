# Streamlit Dossier App

Application Streamlit locale pour :

- televerser un dossier de consultation (fichiers ou ZIP)
- generer la synthese resumee et la synthese detaillee des PDF RC / descriptif
- extraire le bordereau Excel
- generer un fichier `noms_produits.txt`
- enrichir les produits en cherchant leurs occurrences dans le descriptif PDF pour remonter marque, specs, extrait et page
- telecharger un fichier Excel final

## Lancement

Depuis la racine du projet :

```bat
run-redis.cmd
run-backend-api.cmd
run-backend-worker.cmd
run-streamlit.cmd
```

Ou en une commande Docker Compose (recommande pour test complet) :

```bat
run-docker.cmd
```

Puis ouvrir l'URL frontend affichee par `run-docker.cmd`.

Ou directement :

```bat
py -3.13 -m streamlit run streamlit_dossier_app\app.py
```

## Prerequis

- `BuniveraDossierProcessor.exe` dans la racine du projet
- le module `excel extract` deja present
- dependances UI core: `streamlit`, `pypdf`, `pdfplumber`, `pandas`, `openpyxl`, `httpx`
- dependances optionnelles chatbot RAG: `langchain*` + `sentence-transformers` (installees via `streamlit_dossier_app/requirements.txt`)
- Redis actif localement (pour la file ARQ)
- backend Python installe via `backend/requirements.txt`

## Notes

- le mode `gemini` utilise la cle entree dans l'interface ou la variable `GEMINI_API_KEY`
- le mode `local` fonctionne sans cle pour la synthese PDF
- pour le bordereau, l'app permet de choisir les feuilles utiles afin d'eviter `RECAP`
- l'URL du backend est configurable via `DOSSIER_BACKEND_URL` (defaut: `http://127.0.0.1:8000`)
- en Docker, le frontend tourne en mode leger avec `streamlit_dossier_app/requirements.docker.txt` et le chatbot RAG est desactive par defaut
- en Compose Docker, le frontend Next.js est fixe sur `http://127.0.0.1:38501`
- les autres ports hotes restent aleatoires par defaut pour eviter les collisions locales
