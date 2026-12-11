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


if __name__ == "__main__":
    unittest.main()
