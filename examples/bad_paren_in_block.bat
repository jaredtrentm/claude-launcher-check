@echo off
if exist HALT (
  echo Skipped (HALT file present) >> logs\runs.log
  exit /b 0
)
type prompts\agent.txt | claude -p --model sonnet --max-turns 10
