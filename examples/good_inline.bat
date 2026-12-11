@echo off
cd /d "%~dp0"
claude -p "Summarize yesterday's commits in this repo and append the summary to notes\digest.md" ^
  --model sonnet ^
  --allowedTools "Read,Edit,Bash(git log:*)" ^
  --max-turns 15 >> logs\runs.log 2>&1
exit /b %ERRORLEVEL%
