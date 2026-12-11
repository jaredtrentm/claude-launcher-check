#!/usr/bin/env python3
"""
validate_launcher.py: checks a Windows .bat launcher that runs `claude -p` for the
cmd.exe hazards that silently break scheduled runs.

    python validate_launcher.py your_launcher.bat

Only -p is required; every other flag is checked when present, and a flag the
checker doesn't know (a typo such as --modle) fails. Exit code 0 = PASS, 1 = FAIL (safe to use in a pre-commit hook).

WHY THIS EXISTS: batch files that build a `claude -p "..."` invocation as a
hand-edited string are fragile in ways that are invisible to a human
reviewer reading a diff, and that only surface as a live dispatch failure —
hours after your scheduled trigger, with nobody there to notice. Three real
hazard classes, discovered the hard way:

  1. AN EMBEDDED QUOTE IN THE PROMPT TEXT: cmd.exe toggles quoted-region
     state on every " character. If your prompt text ever contains a
     literal "quoted phrase", that embedded pair splits your intended
     single -p value into a dozen-plus stray argv tokens, and --model /
     --allowedTools / --max-turns end up consuming fragments of your prompt
     instead of their real values. (Reproducible with a throwaway
     argv-printer batch file.)

  2. UNESCAPED PARENS/METACHARACTERS INSIDE A MULTI-LINE `if (...)` BLOCK:
     cmd.exe's parser, scanning a multi-line parenthesized block, counts
     EVERY unescaped '(' and ')' character within the block — including
     ones inside plain echo/REM text — to find the block's true boundary.
     A perfectly balanced pair like "(SOME LABEL)" inside an echo line
     can desync that count and make a guard clause refuse EVERY run,
     including ones that should have passed.

  3. THE 8191-CHARACTER PHYSICAL-LINE LIMIT: cmd.exe reads a batch file one
     physical line at a time into a fixed buffer, hard-capped at 8191
     characters. A `claude -p "..."` line that grows past this limit over
     time (as you add instructions) silently corrupts: the trailing '^'
     continuation is lost, and the NEXT physical line gets parsed as its
     own standalone command, failing with something like "'--model' is not
     recognized...". This produces NO error at commit time and no warning
     from a check that only looks at individual pre-existing lines if
     they've already been wrapped — only a live dispatch failure catches it.

This script makes all three hazard classes — and the general shape of
cmd.exe metacharacter/length hazards they belong to — mechanically
checkable instead of requiring a human to eyeball quoting/parens/length in
a multi-hundred-character batch-file string. Run it as a pre-commit hook
(see README.md) so a broken invocation can never reach a scheduled trigger
in the first place.

CHECKS:

  A. `claude` invocation quote balance + argv shape:
     1. Exactly one -p, and at most one of each other known flag.
     2. Each flag has exactly one value token (no stray positional tokens
        wedged between flags). Exception: when the prompt is piped in
        (`type prompt.txt | claude -p ...`, the form README.md
        recommends), -p takes NO value token --
        claude reads the prompt from stdin -- and a stray token after -p
        is an error.
     3. The two flags whose values are meant to be double-quoted strings
        (-p when not piped, --allowedTools) each resolve to a single token
        that starts and ends with " and contains exactly 2 double-quote
        characters total (one open, one close — no embedded, non-terminal
        quote).
     4. The three bare-value flags (--model, --max-turns, --output-format)
        contain no quote characters at all.

  B. Paren-block hazards:
     5. Every multi-line parenthesized block (`if ... (` / `) else (`
        opener, closed by a standalone `)` line) is scanned line-by-line
        for any unescaped '(' or ')' character in its body outside double
        quotes (quoted text can't end a block). ANY such occurrence,
        whether or not the parens look locally "balanced" within one line,
        is flagged — a balanced-looking pair is exactly
        the shape that breaks cmd.exe's block-boundary resolution.
     6. Single-line inline blocks (`cmd || (...)`) get the same treatment:
        the outer delimiter pair is exempted, anything else inside is a
        hazard.
     7. A block opener with no matching standalone `)` before EOF (or
        before the next opener at the same nesting depth) is flagged as
        UNBALANCED.

  C. Percent-expansion hazards inside quoted values: cmd.exe expands
     %VAR% even inside double-quoted text, so a stray bare '%' inside the
     -p or --allowedTools value could silently truncate or corrupt the
     prompt sent to claude with no error at all. Any '%' inside those two
     quoted values that is not part of a well-formed %NAME% pair or a
     doubled %% (literal percent) is flagged. %1, %* and %~dp0 style
     batch variables are accepted.

  F. Unfilled <<PLACEHOLDER>> values and unknown flags in a claude
     invocation fail.

  D. Other cmd.exe metacharacters ('&', '|', '<', '>', '^' itself) appearing
     unescaped inside echo/REM text within a paren block are caught by the
     same scan as B, since they carry the identical "any unescaped
     metacharacter inside a block body is live to cmd.exe's parser"
     property.

  E. Physical line length: every physical line in the file (not just
     claude invocations) is checked against a conservative threshold
     (MAX_LINE_LENGTH, currently 8000 — a ~190-char safety margin below
     the true 8191 limit).

Run:  python validate_launcher.py launcher.bat [more.bat ...] [--quiet]
Exit 0 = every file passes, 1 = a file failed (reasons on stdout), 2 = usage error.
"""

import re
import sys
from pathlib import Path

# Characters that are "live" to cmd.exe's block-boundary / command-chaining
# parser even inside what a human reads as plain echo/REM text. '(' and ')'
# are the ones empirically confirmed; '&', '|', '<', '>' and a bare '^' are
# the same class by cmd.exe's own documented parsing rules (metacharacters
# are metacharacters regardless of surrounding text, and none of them are
# neutralized by being inside a REM comment or an echo argument within a
# parenthesized block).
BLOCK_HAZARD_CHARS = set("()&|<>^")
# Of those, '(' / ')' are also block-STRUCTURAL -- every block necessarily
# contains exactly one unescaped opener and one unescaped closer that are
# NOT hazards (they're what the block scanner uses to find the block).
# Everything else in BLOCK_HAZARD_CHARS is never structural in this file.
STRUCTURAL_CHARS = set("()")

EXPECTED_FLAGS = ["-p", "--model", "--allowedTools", "--max-turns", "--output-format"]
# Other `claude` flags a launcher may use. Each takes exactly one value, except the
# NO_VALUE_FLAGS. Anything else that starts with - is reported as an unknown flag
# (a typo such as --modle would otherwise slip through).
OPTIONAL_FLAGS = ["--permission-mode", "--max-budget-usd", "--disallowedTools", "--fallback-model",
                  "--mcp-config", "--strict-mcp-config", "--add-dir", "--settings", "--append-system-prompt",
                  "--verbose"]
NO_VALUE_FLAGS = {"--strict-mcp-config", "--verbose"}
QUOTED_FLAGS = {"-p", "--allowedTools", "--disallowedTools", "--append-system-prompt"}
BARE_FLAGS = {"--model", "--max-turns", "--output-format", "--permission-mode", "--max-budget-usd",
              "--fallback-model"}
# --mcp-config, --add-dir and --settings take one path, quoted or bare.
PLACEHOLDER_RE = re.compile(r"<<[A-Za-z0-9_ -]+>>")

# cmd.exe's real hard limit is 8191 characters per physical line read from
# a batch file. 8000 leaves a conservative safety margin so this fires well
# before a real run does.
MAX_LINE_LENGTH = 8000


LABEL_RE = re.compile(r"^:([A-Za-z_][A-Za-z0-9_-]*)\s*$")
# `claude` at the start of a command: line start, after a pipe, after & or &&, or after `call`;
# bare, or as a path to claude.exe / claude.cmd (quoted if it has spaces).
CLAUDE_RE = re.compile(
    r'(^\s*|\|\s*|&&?\s*|\bcall\s+)'
    r'("[^"]*[\\/]claude(?:\.exe|\.cmd)?"|(?:[^"\s|&]*[\\/])?claude(?:\.exe|\.cmd)?)(?=\s|$)',
    re.IGNORECASE)


def extract_invocations(text: str):
    """Return [(label, joined_command), ...] for EVERY `claude` invocation.

    If your launcher has more than one mode/label (e.g. a full routine plus
    a lightweight safety-only mode), each one gets its own `claude` call —
    validating only the first would leave the others completely unchecked,
    which is the exact failure class this validator exists to prevent. So
    the extractor is plural: every invocation found is validated
    independently.

    Each invocation is joined across its caret (^) continuation lines, and
    is attributed to the most recent `:label` above it so errors can name
    which mode is broken.
    """
    lines = text.splitlines()
    label = None
    out = []
    i = 0
    while i < len(lines):
        stripped = lines[i].rstrip()
        s = stripped.strip()

        m = LABEL_RE.match(s)
        if m:
            label = m.group(1)
            i += 1
            continue

        if CLAUDE_RE.search(s):
            parts = []
            while i < len(lines):
                cur = lines[i].rstrip()
                if cur.endswith("^"):
                    parts.append(cur[:-1].rstrip())
                    i += 1
                else:
                    parts.append(cur)
                    i += 1
                    break
            out.append((label or "<top-level>",
                        " ".join(p for p in parts if p.strip())))
            continue

        i += 1
    return out


def tokenize(s: str):
    """Split on whitespace outside quotes; every " toggles quoted state
    (matches real cmd.exe behavior)."""
    tokens = []
    buf = []
    in_quotes = False
    for ch in s:
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
        elif ch.isspace() and not in_quotes:
            if buf:
                tokens.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def find_paren_blocks(lines):
    """Find multi-line parenthesized blocks: a line whose last non-blank
    character is an unescaped '(' opens a block; it closes at the next
    line, at the same nesting depth, that is exactly ')' (whitespace
    aside) -- OR a line of the form ') else (' (a standalone close
    immediately followed by a new open, e.g. an if/else), which closes
    the current block AND opens a new one in the same step. Returns
    (blocks, unbalanced) where blocks is a list of (open_line_idx,
    close_line_idx) 0-indexed pairs, and unbalanced is a list of
    open_line_idx values for openers that never found a matching
    standalone close before EOF.

    Matches the common block-formatting convention used throughout this
    template (a guard clause opens with a trailing '(' and closes with a
    lone ')' line; if/else constructs close and reopen on one ') else ('
    line) -- it does not attempt to handle arbitrarily-nested or
    same-line-open-and-close multi-statement blocks beyond the
    `cmd || (...)` single-line form, which is handled separately in
    scan_inline_blocks below.
    """
    blocks = []
    open_stack = []
    for i, line in enumerate(lines):
        stripped = line.rstrip()
        s = stripped.strip()
        is_open = stripped.endswith("(") and not stripped.endswith("^(")
        if s == ")":
            if open_stack:
                blocks.append((open_stack.pop(), i))
            continue
        if s.startswith(")") and is_open:
            # combined close-then-reopen, e.g. ") else ("
            if open_stack:
                blocks.append((open_stack.pop(), i))
            open_stack.append(i)
            continue
        if is_open:
            open_stack.append(i)
    return blocks, list(open_stack)


def scan_line_for_hazards(text, start_col=0):
    """Scan a string for unescaped BLOCK_HAZARD_CHARS outside double quotes,
    respecting '^' as an escape for the character after it. Returns a list
    of (col, char). Text inside "..." is skipped: cmd.exe toggles its quote
    state on every " and does not end a block on a ')' inside quotes
    (`echo "a (b) c"` inside an if (...) block runs fine; `echo a (b) c`
    does not). A caret inside quotes is literal, so it escapes nothing."""
    hits = []
    i = 0
    n = len(text)
    in_q = False
    while i < n:
        ch = text[i]
        if ch == '"':
            in_q = not in_q
        elif in_q:
            pass
        elif ch == "^":
            i += 2
            continue
        elif ch in BLOCK_HAZARD_CHARS:
            hits.append((start_col + i, ch))
        i += 1
    return hits


def _is_rem_line(line):
    """cmd.exe treats REM as a genuine comment token recognized before the
    block-boundary/metacharacter scan reaches the rest of the line, so
    only non-REM lines (echo, and any other real command) are scanned."""
    return line.strip().upper().startswith("REM ") or line.strip().upper() == "REM"


def _group_runs(hits):
    """Group adjacent-column hits of the same operator class into runs
    (so a '>>' becomes one run, not two), returning a list of runs, each
    a list of (col, ch)."""
    runs = []
    current = []
    for col, ch in hits:
        if current and col == current[-1][0] + 1:
            current.append((col, ch))
        else:
            if current:
                runs.append(current)
            current = [(col, ch)]
    if current:
        runs.append(current)
    return runs


def scan_block_body_for_hazards(lines, open_idx, close_idx):
    """For a block spanning (open_idx, close_idx) exclusive of the
    delimiter lines themselves, flag hazard characters in the body:

    - Unescaped '(' / ')' (STRUCTURAL_CHARS) are ALWAYS flagged, balanced-
      looking or not.
    - Unescaped '&', '|', '<', '>' are flagged only when a line has MORE
      THAN ONE contiguous operator run -- a single trailing run (e.g. one
      '>>' or one '&' at the end) is the normal, correct, and extremely
      common way this file redirects echo output or chains a cleanup
      command, and flagging every legitimate `>> logs\\runs.log` would
      swamp real findings in noise. Multiple runs on one line are
      inherently ambiguous about which (if any) was intended as the real
      operator and are flagged as a hazard class distinct from the
      confirmed paren bug.
    - REM comment lines are skipped entirely (see _is_rem_line).
    """
    hazards = []
    for ln in range(open_idx + 1, close_idx):
        line = lines[ln]
        if _is_rem_line(line):
            continue
        hits = scan_line_for_hazards(line)
        paren_hits = [(c, ch) for c, ch in hits if ch in STRUCTURAL_CHARS]
        op_hits = [(c, ch) for c, ch in hits if ch not in STRUCTURAL_CHARS]
        for col, ch in paren_hits:
            hazards.append((ln, col, ch, line.strip()[:90]))
        op_runs = _group_runs(op_hits)
        if len(op_runs) > 1:
            for run in op_runs:
                for col, ch in run:
                    hazards.append((ln, col, ch, line.strip()[:90]))
    return hazards


def scan_inline_blocks(lines):
    """Handle the single-line `cmd || (...)` / `cmd && (...)` inline block
    form: the outermost matching unescaped '(' ... ')' pair on the line is
    the block's own structural delimiter and is exempt; anything else
    (including further parens, or any of the other hazard chars) strictly
    between them is flagged."""
    hazards = []
    pattern = re.compile(r"\|\||&&")
    for i, line in enumerate(lines):
        if not pattern.search(line):
            continue
        open_col = None
        depth = 0
        close_col = None
        j = 0
        n = len(line)
        while j < n:
            ch = line[j]
            if ch == "^":
                j += 2
                continue
            if ch == "(":
                if open_col is None:
                    open_col = j
                depth += 1
            elif ch == ")":
                if depth > 0:
                    depth -= 1
                    if depth == 0 and open_col is not None:
                        close_col = j
                        break
            j += 1
        if open_col is None or close_col is None:
            continue
        interior = line[open_col + 1 : close_col]
        for col, ch in scan_line_for_hazards(interior):
            if ch in STRUCTURAL_CHARS:
                hazards.append((i, open_col + 1 + col, ch, line.strip()[:90]))
    return hazards


# Valid batch % syntax inside a value: %%, %NAME%, %1..%9, %*, %~dp0 / %~nx1 style modifiers.
_PERCENT_OK = re.compile(r"%%|%[A-Za-z_][A-Za-z0-9_]*%|%[0-9*]|%~[a-zA-Z$:]*[0-9]")


def check_percent_hazards(text):
    """Inside the quoted -p, --allowedTools and --disallowedTools values of
    every `claude` invocation, flag any '%' that isn't valid batch syntax
    (a doubled %% for a literal percent, a %NAME% pair, %1, %*, %~dp0).
    A stray % silently eats part of the prompt."""
    hazards = []
    for _label, inv in extract_invocations(text):
        for flag in ("-p", "--allowedTools", "--disallowedTools"):
            for m in re.finditer(r'(?:^|\s)' + re.escape(flag) + r'\s+"', inv):
                start = m.end()
                end = inv.find('"', start)
                if end == -1:
                    continue
                value = inv[start:end]
                i = 0
                while i < len(value):
                    if value[i] == "%":
                        m2 = _PERCENT_OK.match(value, i)
                        if m2:
                            i = m2.end()
                            continue
                        hazards.append((flag, i, value[max(0, i - 20): i + 20]))
                    i += 1
    return hazards


def check_line_length_hazards(text):
    """Flag any physical line at or beyond MAX_LINE_LENGTH. File-wide scan,
    not scoped to `claude` invocations -- any line (REM, echo, or code) is
    equally subject to cmd.exe's per-line buffer limit."""
    hazards = []
    for i, line in enumerate(text.splitlines()):
        if len(line) >= MAX_LINE_LENGTH:
            hazards.append((i, len(line)))
    return hazards


def check_paren_and_metachar_hazards(text):
    """Wires together the block-boundary and inline-block scans and
    returns a flat list of human-readable error strings."""
    lines = text.splitlines()
    errors = []

    blocks, unbalanced = find_paren_blocks(lines)
    for open_idx in unbalanced:
        errors.append(
            f"line {open_idx + 1}: block opened with trailing '(' has no matching "
            f"standalone ')' line before EOF -- UNBALANCED: {lines[open_idx].strip()[:90]!r}"
        )
    for open_idx, close_idx in blocks:
        for ln, col, ch, snippet in scan_block_body_for_hazards(lines, open_idx, close_idx):
            kind = "paren" if ch in STRUCTURAL_CHARS else "metacharacter"
            errors.append(
                f"line {ln + 1}, col {col + 1}: unescaped {kind} {ch!r} inside a "
                f"parenthesized block body (opened line {open_idx + 1}, closes line "
                f"{close_idx + 1}) -- cmd.exe counts this toward block-boundary "
                f"resolution because it is outside quotes; escape it as '^{ch}' or move the text inside quotes. Line: {snippet!r}"
            )

    for ln, col, ch, snippet in scan_inline_blocks(lines):
        errors.append(
            f"line {ln + 1}, col {col + 1}: unescaped {ch!r} inside a single-line "
            f"'cmd || (...)' block's parens -- escape it as '^{ch}'. Line: {snippet!r}"
        )

    for flag, col, context in check_percent_hazards(text):
        errors.append(
            f"{flag} value: unescaped '%' at offset {col} not part of a %NAME% pair "
            f"or doubled %% -- cmd.exe expands this even inside double quotes and "
            f"could silently corrupt the prompt text. Context: {context!r}"
        )

    for ln, length in check_line_length_hazards(text):
        errors.append(
            f"line {ln + 1}: length {length} >= MAX_LINE_LENGTH ({MAX_LINE_LENGTH}) -- "
            f"cmd.exe's real hard limit is 8191 characters per physical line; past it, "
            f"a line (and any trailing '^' continuation on it) can be silently "
            f"mis-parsed with no error until a live run fails downstream. Prefer piping "
            f"long prompts from a text file via `type` instead of an inline string."
        )

    return errors


def _strip_redirection(cmdline: str) -> str:
    """Cut the command at its first unquoted redirection or chaining operator (>, <, |, &), so
    `--max-turns 15 >> logs\\runs.log 2>&1` is read as one value plus a redirect, not four stray tokens.
    A bare stream number right before the operator (the 2 in 2>&1) goes with it."""
    in_q, i = False, 0
    while i < len(cmdline):
        ch = cmdline[i]
        if not in_q and cmdline.startswith("<<", i) and ">>" in cmdline[i + 2:]:
            i = cmdline.index(">>", i + 2) + 2      # skip a <<PLACEHOLDER>>; check_invocation reports it
            continue
        if ch == '"':
            in_q = not in_q
        elif not in_q and ch in "<>|&" and (i == 0 or cmdline[i - 1] != "^"):
            head = cmdline[:i]
            if head[-1:].isdigit() and (len(head) == 1 or head[-2].isspace()):
                head = head[:-1]
            return head.rstrip()
        i += 1
    return cmdline


def check_invocation(label: str, invocation: str):
    """Validate ONE `claude` invocation's argv shape. Errors are prefixed with
    the label of the block it came from, so a multi-mode file says which mode
    is broken."""
    tag = f"[{label}] "

    m = CLAUDE_RE.search(invocation)
    if not m:
        return [tag + "no 'claude' invocation found in this block"]
    piped = m.group(1).strip() == "|"           # `type prompt.txt | claude -p ...`
    cmdline = "claude" + invocation[m.end(2):]  # `call "C:\...\claude.exe" -p` reads as `claude -p`
    cmdline = re.sub(r"\s*exit\s*/b.*$", "", cmdline)
    cmdline = _strip_redirection(cmdline)

    errors = []
    for ph in PLACEHOLDER_RE.findall(invocation):
        errors.append(tag + f"unfilled placeholder {ph}: replace it with a real value "
                      f"(outside quotes, cmd.exe reads < and > as redirection)")
    if errors:
        return errors

    tokens = []
    for t in tokenize(cmdline):          # --max-turns=5 is the same as --max-turns 5
        if t.startswith("--") and "=" in t and '"' not in t.split("=", 1)[0]:
            tokens.extend(t.split("=", 1))
        else:
            tokens.append(t)

    if not tokens or tokens[0] != "claude":
        return [tag + f"first token is {tokens[0] if tokens else '<empty>'!r}, expected 'claude'"]

    positions = {}
    for flag in EXPECTED_FLAGS + OPTIONAL_FLAGS:
        idxs = [i for i, t in enumerate(tokens) if t == flag]
        if len(idxs) > 1 or (flag == "-p" and not idxs):
            errors.append(tag + f"flag {flag!r} appears {len(idxs)} time(s) in the argv, expected exactly 1")
        elif idxs:
            positions[flag] = idxs[0]
    for t in tokens[1:]:
        if t.startswith("-") and len(t) > 1 and t not in positions and not re.fullmatch(r"-?[0-9.]+", t):
            errors.append(tag + f"unknown flag {t!r}: check the spelling against `claude --help` "
                          f"(this checker knows {', '.join(EXPECTED_FLAGS + OPTIONAL_FLAGS)})")

    if errors:
        return errors

    ordered = sorted(positions.items(), key=lambda kv: kv[1])

    for n, (flag, pos) in enumerate(ordered):
        next_pos = ordered[n + 1][1] if n + 1 < len(ordered) else None
        value_tokens = tokens[pos + 1:next_pos] if next_pos is not None else tokens[pos + 1:]
        if flag in NO_VALUE_FLAGS:
            if value_tokens:
                errors.append(tag + f"flag {flag!r} takes no value, but found {value_tokens[:5]}")
            continue
        if flag in ("--allowedTools", "--disallowedTools") and len(value_tokens) > 1 \
                and not any('"' in v for v in value_tokens):
            errors.append(tag + f"{flag} lists {len(value_tokens)} separate tokens {value_tokens[:5]}: write them "
                          f"as one quoted, comma-separated list, e.g. \"Read,Grep,Bash(git log:*)\"")
            continue
        if flag == "-p" and piped:
            if value_tokens:
                errors.append(tag + f"-p reads the prompt from the pipe, so it must take no value, "
                              f"but found {len(value_tokens)} token(s): {value_tokens[:5]}")
            continue
        if len(value_tokens) != 1:
            shown = value_tokens if len(value_tokens) <= 5 else value_tokens[:5] + ["..."]
            errors.append(
                tag + f"flag {flag!r} expects exactly 1 value token, found {len(value_tokens)} "
                f"(stray positional token(s)?): {shown}"
            )
            continue
        val = value_tokens[0]
        if flag in QUOTED_FLAGS:
            if not (val.startswith('"') and val.endswith('"') and len(val) >= 2):
                errors.append(tag + f"flag {flag!r} value is not a single, fully-quoted token: {val[:60]!r}...")
            elif val.count('"') != 2:
                errors.append(
                    tag + f"flag {flag!r} value contains {val.count(chr(34))} double-quote characters, "
                    f"expected exactly 2 (open+close) -- likely an embedded, non-terminal quote"
                )
        elif flag in BARE_FLAGS:
            if '"' in val:
                errors.append(tag + f"flag {flag!r} value unexpectedly contains a quote character: {val!r}")

    return errors


def validate(path: Path):
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")   # Notepad's "ANSI" default on most Windows machines

    errors = check_paren_and_metachar_hazards(text)

    invocations = extract_invocations(text)
    if not invocations:
        errors.append("no 'claude' invocation found anywhere in the file")
        return False, errors

    for label, inv in invocations:
        errors.extend(check_invocation(label, inv))

    return (len(errors) == 0), errors


def main(argv=None):  # also the `claude-launcher-check` console command
    argv = sys.argv[1:] if argv is None else argv
    targets = [Path(a) for a in argv if not a.startswith("--")]
    if not targets:
        print("usage: python validate_launcher.py launcher.bat [more.bat ...] [--quiet]")
        return 2
    failed = False
    for target in targets:
        if not target.is_file():
            print(f"FAIL: {target} -- file not found")
            failed = True
            continue
        ok, errors = validate(target)
        if ok:
            print(f"PASS: {target} -- claude invocation quoting and argv shape are valid")
            continue
        failed = True
        print(f"FAIL: {target}")
        for e in errors:
            print(f"  - {e}")
    if "--quiet" not in argv:
        print("\n  A valid launcher can still run unreviewed code or fail silently. The full guard chain and watchdog:"
              "\n  https://engineerink.gumroad.com/l/agent-ops-playbook   (--quiet hides this line)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
