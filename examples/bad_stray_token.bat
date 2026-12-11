@echo off
type prompts\agent.txt | claude -p "also this" --model sonnet --max-turns 10
