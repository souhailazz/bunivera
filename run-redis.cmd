@echo off
setlocal
docker run --name dossier-redis --rm -p 6379:6379 redis:7-alpine
