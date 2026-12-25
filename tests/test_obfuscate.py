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


    def test_strip_comments_stops_at_every_js_line_terminator(self):
        body = (
            "globalThis.result = 1; // c\u2028globalThis.result = 2;\n"
            "globalThis.result = 3; // c\u2029globalThis.result = 4;\n"
        )
        out = obfuscate.strip_comments(body)
        self.assertIn("globalThis.result = 2", out)
        self.assertIn("globalThis.result = 4", out)
        self.assertEqual(out.count("//"), 0)

    def test_strip_comments_accepts_regex_after_control_condition(self):
        body = (
            "if (true) /[/*]/.test('text');\n"
            "while (false) /[/*]/.test('text');\n"
            "var re = /a\\/b/g;\n"
        )
        out = obfuscate.strip_comments(body)
        self.assertIn("/[/*]/", out)
        self.assertIn("/a\\/b/g", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_keeps_member_console_calls(self):
        body = "globalThis.console.log('x'); globalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_keeps_log_method_declarations(self):
        body = (
            "const logger = { _log() { return 2; } };\n"
            "const cls = class { async _log(v) { return v; } };\n"
            "_log('x');\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertIn("_log() { return 2; }", out)
        self.assertIn("async _log(v) { return v; }", out)
        self.assertIn("(void 0);", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_obfuscate_file_full_pass_handles_scanner_edge_cases(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "edge.user.js"
            path.write_text(
                "// ==UserScript==\n// @name edge\n// ==/UserScript==\n"
                "globalThis.result = 1; // c\u2028globalThis.result = 2;\n"
                "if (true) /[/*]/.test('text');\n"
                "globalThis.console.log('x');\n"
                "const logger = { _log() { return 2; } };\n"
                "_log('x');\n",
                encoding="utf-8",
            )
            obfuscate.obfuscate_file(path)
            out = path.read_text(encoding="utf-8")
            result = node_check(path)
            self.assertEqual(result[0], 0, result[1])
            self.assertIn("globalThis.result", out)


    def test_strip_comments_accepts_regex_after_block_comment(self):
        body = "globalThis.result = /* explanation */ /[/*]/.test('/');\n"
        out = obfuscate.strip_comments(body)
        self.assertIn("/[/*]/.test('/')", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])


    def test_strip_logs_preserves_division_continuation_across_newline(self):
        body = (
            "let n = 1; console.log(n\n"
            " / 2); globalThis.result = 2;\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result = 2;", out)
        self.assertNotIn("console.log", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_preserves_division_after_function_expression(self):
        body = "0; console.log(function() {} / 2); globalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result = 2;", out)
        self.assertNotIn("console.log", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_handles_quoted_paren_in_control_condition(self):
        body = 'if (")") /console.log(1)/.test("consoleXlog1");\n'
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_keeps_division_after_keyword_named_method(self):
        body = "const o = { if() { return 8; } }; globalThis.result = o.if() / 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("o.if() / 2;", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_comments_keeps_regex_operand_after_division(self):
        body = "const n = 8 / /a\\/b/.source.length;\nglobalThis.result = n;\n"
        out = obfuscate.strip_comments(body)
        self.assertIn("/a\\/b/", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_does_not_add_asi_guard_after_control_condition(self):
        body = "if (true)\nconsole.log('x');\nglobalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("if (true)\n(void 0);", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_preserves_division_after_keyword_property(self):
        body = "const config = {in: 8}; console.log(config.in / 2); globalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result = 2;", out)
        self.assertNotIn("console.log", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_regex_after_statement_block(self):
        body = "if (true) {} /console.log(1)/.test('consoleXlog1');\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertEqual(out.count("void 0"), 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_comments_recognizes_regex_after_statement_block(self):
        body = (
            "if (true) {} /[/*]/.test('text');\n"
            "var re = /a\\/b/g;\n"
        )
        out = obfuscate.strip_comments(body)
        self.assertIn("/[/*]/", out)
        self.assertIn("/a\\/b/g", out)

    def test_strip_logs_parenthesizes_replacement_before_optional_chain(self):
        body = "const value = console.log('x')?.missing.value;\n"
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, "const value = (void 0)?.missing.value;\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_comments_keeps_division_after_postfix_operators(self):
        body = (
            "let n = 0; let v = n++ / 2;\n"
            "let m = 4; let w = m-- / 2;\n"
            "globalThis.result = v + w;\n"
        )
        out = obfuscate.strip_comments(body)
        self.assertEqual(out, body)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_preserves_division_after_class_expression(self):
        body = "0; console.log(class X {} / 2); globalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result = 2;", out)
        self.assertNotIn("console.log", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_regex_after_block_with_literal_braces(self):
        for body in (
            "if (true) { const re = /}/; } /console.log(1)/.test('consoleXlog1');\n",
            "if (true) { const re = `}`; } /console.log(1)/.test('consoleXlog1');\n",
        ):
            out = obfuscate.strip_logs(body)
            self.assertIn("/console.log(1)/", out)
            self.assertNotIn("(void 0)", out)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "sample.js"
                path.write_text(out, encoding="utf-8")
                result = node_check(path)
                if result is not None:
                    self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_regex_after_unicode_whitespace(self):
        body = "const re =\u00a0/console.log(1)/; globalThis.result = re.test('consoleXlog1');\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)
        comments = obfuscate.strip_comments(body)
        self.assertEqual(comments, body)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_preserves_asi_boundary_before_previous_expression(self):
        body = "globalThis.result = 1\nconsole.log('x');\nglobalThis.other = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result = 1\n;(void 0);", out)
        self.assertIn("globalThis.other = 2;", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_keeps_identifier_named_of_as_division_operand(self):
        body = "let of = 8; console.log(of / 2); globalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result = 2;", out)
        self.assertNotIn("console.log", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_regex_after_for_of_keyword(self):
        body = "let n = 0; for (const x of /console.log(1)/g) { n++; }\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/g", out)
        self.assertNotIn("(void 0)", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])


    def test_strip_logs_preserves_division_after_regex_literal(self):
        body = "0; console.log(/a/ / 2); globalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result = 2", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_keeps_await_identifier_division_in_script(self):
        body = "'use strict'; const await = 8; console.log(await / 2); globalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result = 2;", out)
        self.assertNotIn("console.log", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_keeps_yield_identifier_division_in_script(self):
        body = "const yield = 8; console.log(yield / 2); globalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result = 2;", out)
        self.assertNotIn("console.log", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_ignores_outer_await_binding_inside_async_function(self):
        body = "const await = 8; async function f(){globalThis.result = await /console.log(1)/.test('consoleXlog1');} f();\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)

    def test_strip_logs_ignores_outer_yield_binding_inside_generator(self):
        body = "const yield = 8; function* g(){globalThis.result = yield /console.log(1)/.test('consoleXlog1');} g();\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)

    def test_strip_logs_recognizes_regex_after_spread_operator(self):
        body = "globalThis.result = [.../console.log(1)/.exec('consoleXlog1')][0];\n"
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_top_level_statement_positions_skip_directive_prologue(self):
        body = "'custom';\n'use strict';\n" + "var a = 1;\n" * 45
        positions = obfuscate._top_level_statement_positions(body)
        after_prologue = body.index("'use strict';") + len("'use strict';")
        self.assertTrue(positions)
        for pos in positions:
            self.assertGreaterEqual(pos, after_prologue, pos)

    def test_top_level_statement_positions_skip_semicolonless_directive(self):
        body = "'custom'\n'use strict'\n" + "var a = 1;\n" * 45
        positions = obfuscate._top_level_statement_positions(body)
        after_prologue = body.index("'use strict'") + len("'use strict'")
        self.assertTrue(positions)
        for pos in positions:
            self.assertGreaterEqual(pos, after_prologue, pos)

    def test_regex_statement_after_semicolonless_arrow_body_is_a_regex(self):
        # A line break after an arrow function body inserts a semicolon, so the
        # slash starts a regex literal, not a division.
        body = "const f = () => {}\n/console.log(1)/.test('consoleXlog1') && (globalThis.result = 2);\n"
        self.assertEqual(obfuscate.strip_logs(body), body)
        self.assertTrue(obfuscate._regex_allowed(body, body.index("/console")))
        # Same line stays division: an arrow body cannot be divided, but the
        # slash is not a statement start.
        same_line = "const g = () => {} / 2"
        self.assertFalse(obfuscate._regex_allowed(same_line, same_line.index("/")))

    def test_strip_logs_recognizes_regex_after_semicolonless_break_continue_debugger(self):
        for statement in ('break', 'continue', 'debugger'):
            body = (
                "for (let i = 0; i < 1; i++) { if (false) " + statement + "\n"
                "/console.log(1)/.test('consoleXlog1') && (globalThis.result = 2); }\n"
            )
            out = obfuscate.strip_logs(body)
            self.assertIn("/console.log(1)/", out, statement)
            self.assertNotIn("(void 0)", out, statement)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "sample.js"
                path.write_text(out, encoding="utf-8")
                result = node_check(path)
                if result is not None:
                    self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_await_regex_in_unparenthesized_async_arrow(self):
        body = (
            "const f = async x => { globalThis.result = "
            "await /console.log(1)/.test('consoleXlog1'); }; f();\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_await_regex_in_async_generator(self):
        body = (
            "async function* g(){globalThis.result = "
            "await /console.log(1)/.test('consoleXlog1');} g().next();\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_preserves_asi_boundary_after_expression_ending_braces(self):
        for body in (
            "const obj = {}\nconsole.log('x'); globalThis.result = 2;\n",
            "const fn = function() {}\nconsole.log('x'); globalThis.result = 2;\n",
            "const Cls = class {}\nconsole.log('x'); globalThis.result = 2;\n",
        ):
            out = obfuscate.strip_logs(body)
            self.assertIn("\n;(void 0);", out, body)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "sample.js"
                path.write_text(out, encoding="utf-8")
                result = node_check(path)
                if result is not None:
                    self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_regex_after_class_heritage_clause(self):
        body = (
            "class X extends Object {} "
            "/console.log(1)/.test('consoleXlog1') && (globalThis.result = 2);\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)
        self.assertTrue(obfuscate._regex_allowed(body, body.index("/console")))

    def test_strip_logs_recognizes_await_regex_in_concise_async_arrow(self):
        body = "const f = async () => await /console.log(1)/.test('consoleXlog1');\n"
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)

    def test_strip_logs_recognizes_yield_regex_in_generator_headers(self):
        for body in (
            "function*g(){ yield /console.log(1)/.test('consoleXlog1'); } g().next();\n",
            "const o = { *g(){ yield /console.log(1)/.test('consoleXlog1'); } };\n",
            "async function*g(){ yield /console.log(1)/.test('consoleXlog1'); } g().next();\n",
        ):
            out = obfuscate.strip_logs(body)
            self.assertEqual(out, body)

    def test_strip_logs_keeps_division_after_regex_with_escaped_slash(self):
        body = "0; console.log(/a\\/b/ / 2); globalThis.result = 2;\n"
        out = obfuscate.strip_logs(body)
        self.assertNotIn("console.log", out)
        self.assertIn("globalThis.result = 2;", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_bounds_concise_arrow_context_to_its_body(self):
        body = (
            "async function f(){const noop = () => 0; globalThis.result = "
            "await /console.log(1)/.test('consoleXlog1');} f();\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_await_regex_in_computed_async_method(self):
        body = (
            "const o = { async ['m'](){globalThis.result = "
            "await /console.log(1)/.test('consoleXlog1');}}; o.m();\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_preserves_division_after_keyword_named_member_call(self):
        body = (
            "const o={if(){return 8;}}; console.log(o.if()/2); "
            "globalThis.result=2;\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertIn("globalThis.result=2;", out)
        self.assertEqual(out.count("(void 0)"), 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_regex_after_block_containing_division(self):
        body = (
            "const r=/a/; if(true){1/2;} "
            "/console.log(1)/.test('consoleXlog1') && "
            "(globalThis.result=2);\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertIn("/console.log(1)/", out)
        self.assertNotIn("(void 0)", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_keeps_concise_arrow_context_across_continued_expression(self):
        body = (
            "const f = async () => true\n"
            "&& await /console.log(1)/.test('consoleXlog1');\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)

    def test_strip_logs_recognizes_await_regex_in_keyword_named_async_method(self):
        body = (
            "const o = {async if(){globalThis.result = "
            "await /console.log(1)/.test('consoleXlog1');}}; o.if();\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)

    def test_strip_logs_recognizes_await_regex_in_quoted_async_method(self):
        body = (
            "const o = {async 'm'(){globalThis.result = "
            "await /console.log(1)/.test('consoleXlog1');}}; o.m();\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)

    def test_strip_logs_preserves_division_after_generator_function_expression(self):
        body = "0; console.log(function*g(){} / 2); globalThis.result=2;\n"
        out = obfuscate.strip_logs(body)
        self.assertNotIn("console.log", out)
        self.assertIn("globalThis.result=2;", out)
        self.assertEqual(out.count("(void 0)"), 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_await_regex_in_for_await_loop(self):
        body = (
            "async function f(){ for await (const x of xs) { globalThis.result = "
            "await /console.log(1)/.test('consoleXlog1'); } } f();\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def _assert_strip_logs_stays_valid(self, body, expected):
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, expected)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_class_header_scan_stops_at_earlier_statement(self):
        body = (
            "const C = class extends Object {}; if (true) {} "
            "/console.log(1)/.test('consoleXlog1') && (globalThis.result = 2);\n"
        )
        self._assert_strip_logs_stays_valid(body, body)

    def test_strip_logs_enclosing_function_scan_skips_regex_literals(self):
        body = (
            "async function f(){const r=/=>/; globalThis.result="
            "await /console.log(1)/.test('consoleXlog1');} f();\n"
        )
        self._assert_strip_logs_stays_valid(body, body)

    def test_strip_logs_does_not_split_keyword_operand_across_lines(self):
        self._assert_strip_logs_stays_valid(
            "globalThis.result = typeof\nconsole.log('x'); globalThis.done = true;\n",
            "globalThis.result = typeof\n(void 0); globalThis.done = true;\n",
        )
        self._assert_strip_logs_stays_valid(
            "async function f(){ return await\nconsole.log('x'); } f();\n",
            "async function f(){ return await\n(void 0); } f();\n",
        )

    def test_strip_logs_guards_identifier_named_like_an_operand_keyword(self):
        self._assert_strip_logs_stays_valid(
            "const of=8; const x=of\nconsole.log('x'); globalThis.result=x;\n",
            "const of=8; const x=of\n;(void 0); globalThis.result=x;\n",
        )
        self._assert_strip_logs_stays_valid(
            "const o={new:3}; const y=o.new\nconsole.log('x'); globalThis.result=y;\n",
            "const o={new:3}; const y=o.new\n;(void 0); globalThis.result=y;\n",
        )

    def test_strip_logs_repeated_await_regex_operands_stay_fast(self):
        import time
        body = "async function f(){" + "await /x/;" * 24 + "} f();\n"
        start = time.monotonic()
        out = obfuscate.strip_logs(body)
        obfuscate.strip_comments(body)
        self.assertEqual(out, body)
        self.assertLess(time.monotonic() - start, 3.0)

    def test_strip_logs_keeps_member_console_call_with_whitespace(self):
        body = "globalThis . console.log('x'); globalThis.result=2;\n"
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_skips_html_open_comment_lines(self):
        body = "<!-- console.log(\nglobalThis.result = 2;\n"
        self.assertEqual(obfuscate.strip_logs(body), body)
        mid = "var a = 1; <!-- console.log(x\nvar b = 2;\n"
        self.assertEqual(obfuscate.strip_logs(mid), mid)

    def test_strip_logs_preserves_division_after_class_expression_call_heritage(self):
        for body in (
            "0; console.log(class X extends base() {} / 2); globalThis.result = 2;\n",
            "0; console.log(class extends mixin(A, B) {} / 2); globalThis.result = 2;\n",
            "0; console.log(class X extends mixins[0] {} / 2); globalThis.result = 2;\n",
        ):
            out = obfuscate.strip_logs(body)
            self.assertNotIn("console.log", out, body)
            self.assertIn("globalThis.result = 2;", out, body)
            self.assertEqual(out.count("(void 0)"), 1, body)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "sample.js"
                path.write_text(out, encoding="utf-8")
                result = node_check(path)
                if result is not None:
                    self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_for_await_braceless_loop_before_else(self):
        self._assert_strip_logs_stays_valid(
            "async function f(){ if(true) for await (const x of [1])\n"
            "console.log('x'); else globalThis.result=1; } f();\n",
            "async function f(){ if(true) for await (const x of [1])\n"
            "(void 0); else globalThis.result=1; } f();\n",
        )

    def test_strip_logs_recognizes_regex_after_indexed_class_declaration_heritage(self):
        body = (
            "class X extends [Object][0] {}\n"
            "/console.log(1)/.test('consoleXlog1') && (globalThis.result = 2);\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)
        self.assertTrue(obfuscate._regex_allowed(body, body.index("/console")))

    def test_strip_logs_recognizes_regex_after_case_block(self):
        for body in (
            "switch(1){case 1: {} /console.log(1)/.test('consoleXlog1') "
            "&& (globalThis.result=2);}\n",
            "label: {} /console.log(1)/.test('consoleXlog1') "
            "&& (globalThis.result=2);\n",
        ):
            out = obfuscate.strip_logs(body)
            self.assertEqual(out, body)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "sample.js"
                path.write_text(out, encoding="utf-8")
                result = node_check(path)
                if result is not None:
                    self.assertEqual(result[0], 0, result[1])

    def test_closing_brace_keeps_object_property_blocks_as_expressions(self):
        for body in (
            "const o = {a: {}};\n",
            "const o = {default: {}};\n",
            "const o = cond ? a : {};\n",
        ):
            inner_close = body.index('}')
            self.assertFalse(
                obfuscate._closing_brace_is_block(body, inner_close), body)

    def test_strip_logs_recognizes_regex_after_class_declaration_call_heritage(self):
        body = (
            "class X extends base() {}\n"
            "/console.log(1)/.test('consoleXlog1') && (globalThis.result = 2);\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)

    def test_strip_logs_recognizes_regex_after_async_function_declaration(self):
        for body in (
            "async function f() {}\n"
            "/console.log(1)/.test('consoleXlog1') && (globalThis.result = 2);\n",
            "async function* g() {}\n"
            "/console.log(1)/.test('consoleXlog1') && (globalThis.result = 2);\n",
        ):
            out = obfuscate.strip_logs(body)
            self.assertEqual(out, body)


    def test_strip_logs_reads_of_in_classic_for_as_identifier(self):
        self._assert_strip_logs_stays_valid(
            "0; console.log((()=>{for (let of=8, x=of /2; x>0; x--){} "
            "return 2;})()); globalThis.result=2;\n",
            "0; (void 0); globalThis.result=2;\n",
        )

    def test_strip_logs_allows_regex_after_prefix_update(self):
        self._assert_strip_logs_stays_valid(
            "0; console.log(++/[console.log(]/.lastIndex); globalThis.result=2;\n",
            "0; (void 0); globalThis.result=2;\n",
        )

    def test_strip_logs_guards_statement_after_regex_literal_initializer(self):
        self._assert_strip_logs_stays_valid(
            "const r=/x/\nconsole.log('x'); globalThis.result=2;\n",
            "const r=/x/\n;(void 0); globalThis.result=2;\n",
        )

    def test_strip_logs_recognizes_regex_after_of_in_for_await_head(self):
        body = (
            "async function f(){ for await (const x of /console.log(1)/"
            ".exec('consoleXlog1')) { globalThis.result = 2; } } f();\n"
        )
        self._assert_strip_logs_stays_valid(body, body)

    def test_strip_logs_scans_ecmascript_whitespace_before_asi_guard(self):
        self._assert_strip_logs_stays_valid(
            "const x=8\n\u00a0console.log('x'); globalThis.result=x;\n",
            "const x=8\n\u00a0;(void 0); globalThis.result=x;\n",
        )

    def test_strip_logs_keeps_xor_expression_continuation_without_guard(self):
        self._assert_strip_logs_stays_valid(
            "globalThis.result = 1 ^\nconsole.log('x'); globalThis.done=true;\n",
            "globalThis.result = 1 ^\n(void 0); globalThis.done=true;\n",
        )
    def test_strip_logs_recognizes_await_regex_in_private_async_method(self):
        body = (
            "class C{async #m(){globalThis.result=await "
            "/console.log(1)/.test('consoleXlog1');}run(){return this.#m();}}"
            "new C().run();\n"
        )
        out = obfuscate.strip_logs(body)
        self.assertEqual(out, body)
        self.assertEqual(obfuscate._function_header_kind(body, body.index('{', body.index(')'))), 'async')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.js"
            path.write_text(out, encoding="utf-8")
            result = node_check(path)
            if result is not None:
                self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_yield_regex_in_private_generator_methods(self):
        bodies = (
            "class C{*#g(){globalThis.result=yield /console.log(1)/.test('consoleXlog1');}"
            "run(){return this.#g().next();}}new C().run();\n",
            "class C{async *#g(){globalThis.result=await /console.log(1)/.test('consoleXlog1');}"
            "run(){return this.#g();}}new C().run();\n",
        )
        for body, kind in zip(bodies, ('generator', 'async_generator')):
            out = obfuscate.strip_logs(body)
            self.assertEqual(out, body)
            self.assertEqual(obfuscate._function_header_kind(body, body.index('{', body.index(')'))), kind)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "sample.js"
                path.write_text(out, encoding="utf-8")
                result = node_check(path)
                if result is not None:
                    self.assertEqual(result[0], 0, result[1])

    def test_strip_logs_recognizes_regex_with_semicolon_in_for_of_head(self):
        body = (
            "for (const x of /console.log(1);/.exec('consoleXlog1;')) "
            "{ globalThis.result = 2; }\n"
        )
        self._assert_strip_logs_stays_valid(body, body)


if __name__ == "__main__":
    unittest.main()
