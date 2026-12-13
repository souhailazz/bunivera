@echo off
setlocal
py -3.13 -m arq backend.app.worker.WorkerSettings
