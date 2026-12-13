# Backend API (FastAPI + ARQ + SQLite)

Ce backend fournit une API persistante pour le frontend Next.js :

- sauvegarde des dossiers televerses dans une base SQLite
- execution asynchrone des traitements via ARQ + Redis
- stockage des sorties (artifacts) avec telechargement via API

## Prerequis

- Python 3.13
- Redis en local (par defaut `redis://127.0.0.1:6379/0`)

## Installation

Depuis la racine du projet :

```bat
py -3.13 -m pip install -r backend\requirements.txt
```

## Variables d'environnement (optionnel)

- `REDIS_URL` (defaut: `redis://127.0.0.1:6379/0`)
- `DOSSIER_BACKEND_STORAGE` (defaut: `backend_data` dans la racine)
- `DOSSIER_BACKEND_DB` (defaut: `<storage>/app.db`)

## Lancer l'API

```bat
run-backend-api.cmd
```

## Lancer le worker ARQ

```bat
run-backend-worker.cmd
```

Le worker doit tourner en parallele de l'API pour executer les jobs.

## Redis (option rapide via Docker)

```bat
run-redis.cmd
```

Si Docker n'est pas disponible, utilise une installation Redis locale et ajuste `REDIS_URL` si necessaire.

## Lancement full stack via Compose

Depuis la racine du projet :

```bat
run-docker.cmd
```

Services exposes :

- Frontend fixe : `http://127.0.0.1:38501`
- `run-docker.cmd` affiche les URLs exactes apres le build
- ou utilise `docker compose port backend-api 8000`
- les autres ports hotes restent aleatoires par defaut pour eviter les conflits locaux
