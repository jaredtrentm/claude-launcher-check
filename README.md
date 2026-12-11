# claude-launcher-check

**Catch the cmd.exe bugs that silently break a scheduled Claude Code agent on Windows, before they reach Task Scheduler.**

If you run `claude -p` from a `.bat` file on a schedule, three cmd.exe behaviors can break it with no warning when you commit. You find out days later, when the agent has quietly stopped working:

```
'--model' is not recognized as an internal or external command,
operable program or batch file.
```

This is a single-file checker (Python 3.8+, standard library only) that reads your launcher the way cmd.exe does and fails fast.

```
> python validate_launcher.py run_agent.bat
FAIL: run_agent.bat
  - line 3, col 16: unescaped paren '(' inside a parenthesized block body (opened line 2, closes line 5) --
    cmd.exe counts this toward block-boundary resolution regardless of context; escape it as '^('.
    Line: 'echo Skipped (HALT file present) >> logs\runs.log'
```

## What it catches

| Hazard | What happens | Example |
|---|---|---|
| **Line past 8,191 characters** | cmd.exe reads a batch file one physical line at a time into a fixed 8,191-character buffer. A long `claude -p "..."` line gets cut off, and the next line runs as its own command. | your prompt grew by one paragraph |
| **Embedded quotes in the prompt** | Every `"` toggles quoting, so `"List every "TODO" comment"` splits into stray arguments, and `--model` and `--max-turns` swallow pieces of your prompt. | [`bad_embedded_quote.bat`](examples/bad_embedded_quote.bat) |
| **Parentheses inside an `if (...)` block** | cmd.exe counts every unescaped `(` and `)` in a block, even inside `echo` text. `echo Skipped (HALT)` can end the block early, so a guard misfires on every run. | [`bad_paren_in_block.bat`](examples/bad_paren_in_block.bat) |
| **Stray tokens between flags** | A flag that ends up with two values means quoting broke upstream. A piped prompt with a value after `-p` is the same bug. | [`bad_stray_token.bat`](examples/bad_stray_token.bat) |
| **A bare `%` in the prompt** | cmd.exe expands `%VAR%` even inside quotes, so `10% off` can silently eat part of your prompt. Write `%%`. | see the tests |

Redirects like `>> logs\runs.log 2>&1` are understood, and so are `<<PLACEHOLDER>>` values in templates. Files saved as UTF-8 or as Notepad's "ANSI" both work.

## Use it

**One-off:**

```
python validate_launcher.py run_agent.bat
```

Pass as many `.bat` files as you like. Exit code `0` means every file passed, `1` means at least one failed, and `2` is a usage error.

**As a git pre-commit hook** with [pre-commit](https://pre-commit.com), so a broken launcher can't even be committed:

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/jaredtrentm/claude-launcher-check
    rev: v1.0.0
    hooks:
      - id: claude-launcher-check
```

**As a command:** `pip install git+https://github.com/jaredtrentm/claude-launcher-check`, then `claude-launcher-check run_agent.bat`.

`--quiet` drops the one-line note at the end of the output.

## The real fix for a long prompt

Don't put the prompt on the command line at all. Keep it in a text file and pipe it in:

```bat
type prompts\nightly_digest.txt | claude -p ^
  --model sonnet ^
  --allowedTools "Read,Grep,WebSearch" ^
  --max-turns 20 ^
  --output-format json >> logs\runs.log 2>&1
```

`type` doesn't parse the file, so the prompt can grow as long as you like, and quotes and `%` inside it are safe. See [`good_piped.bat`](examples/good_piped.bat).

## Tests

```
python -m unittest discover tests
```

CI runs them on Windows (Python 3.9, 3.10, 3.13) and Linux (3.10, 3.13). The checker uses only the standard library and also runs on 3.8.

## A valid launcher is only the start

This checker covers one layer. A launcher can pass it and still:
- run code from an unreviewed branch;
- run twice at once;
- report "success" to Task Scheduler when the agent failed;
- stop running without anyone noticing.

**[Run Claude Code Unattended: The Agent Ops Reliability Playbook](https://engineerink.gumroad.com/l/agent-ops-playbook)** is the full setup. It has Windows and macOS/Linux editions, each with a self-test you run before scheduling anything, and includes:
- a guard-chain launcher: HALT kill switch, branch guard, time gates and an atomic lock;
- a watchdog that alerts on silence, not just errors;
- the Task Scheduler exit-code fix;
- an emergency runbook.

## License

MIT. Use it, fork it, ship it in your own projects.
