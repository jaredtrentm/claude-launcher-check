"""Tests for validate_launcher.py. Run: python -m unittest discover tests"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import validate_launcher as vl  # noqa: E402

EX = ROOT / "examples"


def check(text, encoding="utf-8"):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "launcher.bat"
        p.write_bytes(text.replace("\n", "\r\n").encode(encoding))
        return vl.validate(p)


class Examples(unittest.TestCase):
    def test_good_examples_pass(self):
        for name in ("good_piped.bat", "good_inline.bat"):
            ok, errors = vl.validate(EX / name)
            self.assertTrue(ok, f"{name}: {errors}")

    def test_bad_examples_fail(self):
        for name in ("bad_embedded_quote.bat", "bad_paren_in_block.bat", "bad_stray_token.bat"):
            ok, _ = vl.validate(EX / name)
            self.assertFalse(ok, name)


class Hazards(unittest.TestCase):
    def test_line_past_8191_limit(self):
        ok, errors = check('claude -p "' + "x" * 8100 + '" --model sonnet\n')
        self.assertFalse(ok)
        self.assertTrue(any("MAX_LINE_LENGTH" in e for e in errors))

    def test_line_under_limit(self):
        ok, errors = check('claude -p "' + "x" * 7000 + '" --model sonnet\n')
        self.assertTrue(ok, errors)

    def test_escaped_parens_in_block_pass(self):
        ok, errors = check("if exist HALT (\n  echo Skipped ^(HALT^) >> log.txt\n  exit /b 0\n)\n"
                           "type p.txt | claude -p --model sonnet\n")
        self.assertTrue(ok, errors)

    def test_stray_percent_in_prompt(self):
        ok, errors = check('claude -p "cut costs by 10% this week" --model sonnet\n')
        self.assertFalse(ok)
        self.assertTrue(any("%" in e for e in errors))

    def test_doubled_percent_passes(self):
        ok, errors = check('claude -p "cut costs by 10%% this week" --model sonnet\n')
        self.assertTrue(ok, errors)

    def test_redirect_after_flags_is_not_a_stray_token(self):
        ok, errors = check('claude -p "hi" --model sonnet --max-turns 5 >> logs\\runs.log 2>&1\n')
        self.assertTrue(ok, errors)

    def test_missing_p_flag(self):
        ok, _ = check("claude --model sonnet\n")
        self.assertFalse(ok)

    def test_no_claude_call(self):
        ok, errors = check("@echo off\necho nothing here\n")
        self.assertFalse(ok)
        self.assertTrue(any("no 'claude' invocation" in e for e in errors))

    def test_ansi_encoded_file(self):
        # Notepad's "ANSI" (cp1252) with a curly apostrophe must not crash the checker
        ok, errors = check('REM don’t touch\nclaude -p "hi" --model sonnet\n', encoding="cp1252")
        self.assertTrue(ok, errors)


class Cli(unittest.TestCase):
    def test_exit_codes(self):
        self.assertEqual(vl.main([str(EX / "good_piped.bat"), "--quiet"]), 0)
        self.assertEqual(vl.main([str(EX / "good_piped.bat"), str(EX / "bad_stray_token.bat"), "--quiet"]), 1)
        self.assertEqual(vl.main(["--quiet"]), 2)


class RealWorldLaunchers(unittest.TestCase):
    """Launchers people actually write: each must get the right verdict."""

    def test_quoted_parens_inside_block_pass(self):
        # verified in cmd.exe: parens inside quotes don't end the block
        ok, errors = check('if not exist HALT (\n  claude -p "hi" --allowedTools "Bash(git log:*)" --max-turns 5\n)\n')
        self.assertTrue(ok, errors)

    def test_unquoted_paren_inside_block_fails(self):
        ok, _ = check("if exist HALT (\n  echo Skipped (HALT)\n)\nclaude -p \"hi\"\n")
        self.assertFalse(ok)

    def test_optional_flags_pass(self):
        ok, errors = check('claude -p "hi" --model sonnet --permission-mode acceptEdits --max-budget-usd 2.50 '
                           '--disallowedTools "Bash(git push:*)" --max-turns 5\n')
        self.assertTrue(ok, errors)

    def test_misspelled_flag_fails(self):
        ok, errors = check('claude -p "hi" --modle sonnet\n')
        self.assertFalse(ok)
        self.assertTrue(any("unknown flag" in e for e in errors))

    def test_stray_token_after_optional_flag_fails(self):
        ok, _ = check('claude -p "hi" --permission-mode acceptEdits STRAY\n')
        self.assertFalse(ok)

    def test_stray_token_after_output_format_fails(self):
        ok, _ = check('claude -p "hi" --output-format json STRAY\n')
        self.assertFalse(ok)

    def test_unfilled_placeholder_fails(self):
        ok, errors = check('claude -p "hi" --model <<YOUR_MODEL>>\n')
        self.assertFalse(ok)
        self.assertTrue(any("placeholder" in e for e in errors))

    def test_call_and_full_paths_are_found(self):
        for line in ('call claude -p "hi" --model sonnet',
                     'cd /d %~dp0 && claude -p "hi" --model sonnet',
                     '"C:\\Program Files\\nodejs\\claude.cmd" -p "hi" --model sonnet',
                     'call %USERPROFILE%\\.local\\bin\\claude.exe -p "hi"'):
            ok, errors = check(line + "\n")
            self.assertTrue(ok, f"{line}: {errors}")

    def test_equals_form_flags_pass(self):
        ok, errors = check('claude -p "hi" --max-turns=5 --model=sonnet\n')
        self.assertTrue(ok, errors)

    def test_batch_variables_in_prompt_pass(self):
        ok, errors = check('claude -p "summarize %~dp0notes.md for %1 at %DATE%" --model sonnet\n')
        self.assertTrue(ok, errors)

    def test_percent_checked_in_every_invocation(self):
        ok, _ = check(':full\nclaude -p "fine" --model sonnet\n:lite\nclaude -p "10% off" --model haiku\n')
        self.assertFalse(ok)

    def test_percent_in_echo_text_is_not_the_prompt(self):
        ok, errors = check('echo about to run -p "50% done"\nclaude -p "hi" --model sonnet\n')
        self.assertTrue(ok, errors)

    def test_space_separated_tool_list_gets_a_clear_message(self):
        ok, errors = check('claude -p "hi" --allowedTools Read Edit\n')
        self.assertFalse(ok)
        self.assertTrue(any("comma-separated" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
