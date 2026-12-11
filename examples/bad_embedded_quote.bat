@echo off
REM The "TODO" quotes inside the prompt end the -p value early.
claude -p "List every "TODO" comment in src and open an issue for each" ^
  --model sonnet ^
  --max-turns 10
