@echo off
setlocal

powershell -ExecutionPolicy Bypass -File "%~dp0scripts\run-docker.ps1"
