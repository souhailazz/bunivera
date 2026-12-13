@echo off
setlocal
py -3.13 -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
