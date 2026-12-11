@echo off
REM Recommended: keep the prompt in a text file and pipe it in. It can grow as long as you like.
cd /d "%~dp0"
if not exist logs mkdir logs
type prompts\nightly_digest.txt | claude -p ^
  --model sonnet ^
  --allowedTools "Read,Grep,WebSearch" ^
  --max-turns 20 ^
  --output-format json >> logs\runs.log 2>&1
exit /b %ERRORLEVEL%
