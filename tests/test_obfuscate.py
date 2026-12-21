import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import obfuscate


def node_check(path):
    node = shutil.which("node")
    if not node:
        return None
    proc = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
    return proc.returncode, proc.stderr


class ObfuscateTests(unittest.TestCase):
    def test_strip_comments_keeps_strings_regex_and_templates(self):
        body = (
            "'use strict';\n"
            "var url = 'https://example.com/a//b'; // real comment\n"
            "var re = /[^']/g; /* block comment */\n"
            "var tpl = `https://example.com/x//y`;\n"
            "var obj = {\n  a: 1,\n  b: \"x /* keep */ z\"\n};\n"
        )
        out = obfuscate.strip_comments(body)
        self.assertIn("'https://example.com/a//b'", out)
        self.assertIn("/[^']/g", out)
        self.assertIn("`https://example.com/x//y`", out)
        self.assertIn('"x /* keep */ z"', out)
        self.assertNotIn("real comment", out)
        self.assertNotIn("block comment", out)

    def test_strip_logs_preserves_expression_context(self):
        body = (
            "const label = cond ? console.log('yes', foo()) : console.log('no; really');\n"
            "console.log('statement');\n"
            "const keep = 'console.log(not a call)';\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertEqual(out.count("void 0"), 3)
        self.assertIn("console.log(not a call)", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_preserves_nested_template_literal_text(self):
        body = (
            "const text = `${`console.log(1)`}`;\n"
            "console.log('outer');\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertIn("`${`console.log(1)`}`", out)
        self.assertEqual(out.count("void 0"), 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_inject_dead_code_does_not_split_do_while(self):
        body = "\n".join(["do work(); while (cond);" for _ in range(60)])
        obfuscate.random.seed(7)
        out = obfuscate.inject_dead_code(body)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_inject_dead_code_does_not_split_if_else(self):
        body = "\n".join(["if (cond) work(); else other();" for _ in range(60)])
        obfuscate.random.seed(7)
        out = obfuscate.inject_dead_code(body)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_inject_dead_code_stays_out_of_object_literals(self):
        body = "\n".join([f"var value{i} = {i};" for i in range(60)]) + (
            "\nvar config = {\n  first: 1,\n  second: 2\n};\n"
        )
        obfuscate.random.seed(7)
        out = obfuscate.inject_dead_code(body)
        self.assertIn("var config = {\n  first: 1,\n  second: 2\n};", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_obfuscate_file_output_is_valid_javascript(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "script.user.js"
            body = "\n".join([f"var value{i} = {i};" for i in range(60)])
            path.write_text(
                "// ==UserScript==\n// @name test\n// ==/UserScript==\n"
                "(function () {\n"
                "  'use strict';\n"
                "  var url = 'https://example.com/a//b';\n"
                f"  {body}\n"
                "  var config = {\n    first: 1,\n    second: 2\n  };\n"
                "  return url;\n"
                "})();\n",
                encoding="utf-8",
            )
            obfuscate.obfuscate_file(path)
            out = path.read_text(encoding="utf-8")
            self.assertIn("// ==UserScript==", out)
            self.assertIn("https://example.com/a//b", out)
            result = node_check(path)
            self.assertEqual(result[0], 0, result[1])


if __name__ == "__main__":
    unittest.main()
