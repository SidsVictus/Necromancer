@echo off
rem Start Nemotron 3.5 Bolt E4B on this machine's GPU, free, as an OpenAI-style server.
rem
rem   Double-click this file, or run:  tools\local\start_bolt.cmd [folder]
rem
rem Get the files first with: python tools/local/get_bolt.py
rem The server listens on http://127.0.0.1:8080/v1 (this machine only). The Archivist reaches it
rem as provider "local", model "nemotron-bolt". Close the window, or press Ctrl+C, to stop it.
rem
rem 4 slots answer at once, sharing 16,384 tokens of context (4,096 each: the longest pool prompt
rem is about 2,600 tokens plus up to 1,024 for the answer). Reasoning is off, which is how
rem NVIDIA's hosted Bolt answered in the day run. If the GPU runs out of memory, change -ngl 999
rem to a smaller number such as 30: layers left off the GPU run on the CPU, slower.

setlocal
set "ROOT=D:\Launchers\OPENCODE\local-llm"
if not "%~1"=="" set "ROOT=%~1"
set "EXE=%ROOT%\llama.cpp-b11459-cuda13.4\llama-server.exe"
if not exist "%EXE%" set "EXE=%ROOT%\llama.cpp-b11459-cuda12.4\llama-server.exe"
set "MODEL=%ROOT%\models\Nemotron-3.5-Bolt-E4B-Q4_K_M.gguf"

if not exist "%EXE%" (
  echo llama-server.exe not found under %ROOT%. Run: python tools/local/get_bolt.py
  pause
  exit /b 1
)
if not exist "%MODEL%" (
  echo Model file missing: %MODEL%. Run: python tools/local/get_bolt.py
  pause
  exit /b 1
)

rem Optional tuning: the first line of bolt_flags.txt, next to this file, is added at the end
rem (a setting given there replaces the same one above, e.g. -np 8 -c 32768).
set "EXTRA="
if exist "%~dp0bolt_flags.txt" set /p EXTRA=<"%~dp0bolt_flags.txt"
if defined EXTRA echo Extra settings from bolt_flags.txt: %EXTRA%

title Bolt local server (port 8080)
"%EXE%" -m "%MODEL%" --alias nemotron-bolt --host 127.0.0.1 --port 8080 -c 16384 -np 4 -ngl 999 --jinja --reasoning off --metrics %EXTRA%
pause
