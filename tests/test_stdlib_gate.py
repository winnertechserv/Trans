# SPDX-License-Identifier: Apache-2.0
"""The gate that keeps the repo installable with nothing installed.

Trans is stdlib-only on purpose, and the only thing that makes that a fact rather than a
claim in a README is a check that fails when it stops being true. These tests guard the
check itself, in both directions, because the version it replaced was wrong in both.

It was a grep for five package names. That missed any dependency nobody had listed, and
it flagged `import yfinance` inside a string — the source of a worker that runs in the
TradingAgents virtualenv, where yfinance is supposed to be. Text is not a statement. So
the first test here is the bug: a third-party name inside a string literal is not an
import, and a real one next to it still is.
"""
import ast
import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _gate():
    """Load the gate by path. It lives in scripts/, which is not an import root."""
    path = os.path.join(ROOT, "scripts", "check_stdlib.py")
    spec = importlib.util.spec_from_file_location("check_stdlib", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


G = _gate()


def found(src):
    """The module names the gate says this source imports."""
    return [m for m, _ in G.imports(ast.parse(src))]


class WhatCountsAsAnImport(unittest.TestCase):
    def test_a_dependency_named_inside_a_string_is_not_an_import(self):
        # The exact shape of app/yahoo_valuations.py: worker source held as a string,
        # handed to another interpreter. The old grep failed the build on this.
        src = (
            "import json, subprocess\n"
            "_WORKER = r'''\n"
            "import yfinance as yf\n"
            "print(yf.Ticker('PHONECO').info)\n"
            "'''\n"
            "subprocess.run([VENV, '-c', _WORKER])\n"
        )
        self.assertNotIn("yfinance", found(src))

    def test_but_a_real_import_in_the_same_file_is_still_caught(self):
        # Otherwise the fix above would be a hole: a module could carry worker source
        # and quietly import the dependency too.
        src = ("_WORKER = '''\nimport yfinance\n'''\n"
               "import yfinance as yf\n")
        self.assertIn("yfinance", found(src))

    def test_a_comment_is_not_an_import_either(self):
        self.assertEqual(found("# import pandas\nimport os\n"), ["os"])

    def test_it_sees_an_import_wherever_it_is_written(self):
        # Indented inside a function, or inside a try — both run, so both count.
        src = ("def f():\n    import requests\n"
               "try:\n    import numpy\nexcept ImportError:\n    numpy = None\n")
        self.assertEqual(sorted(found(src)), ["numpy", "requests"])

    def test_from_imports_are_reported_by_their_module(self):
        self.assertEqual(found("from pandas.io import sql\n"), ["pandas.io"])

    def test_an_import_spelled_as_a_call_is_still_an_import(self):
        # Invisible to a grep for `^import`, and the obvious way around a gate.
        for src in ('yf = __import__("yfinance")\n',
                    'import importlib\nm = importlib.import_module("yfinance")\n'):
            self.assertIn("yfinance", found(src), src)

    def test_a_relative_import_is_ours_by_construction(self):
        self.assertEqual(found("from . import db\nfrom .x import y\n"), [])


class WhatIsAllowed(unittest.TestCase):
    def test_the_standard_library_is_allowed(self):
        for name in ("os", "sqlite3", "http", "datetime", "__future__"):
            self.assertIn(name, G.known(), name)

    def test_this_repos_own_modules_are_allowed(self):
        # app/*.py import each other by bare name, because every entry point puts its own
        # directory on sys.path first. Those are not dependencies.
        for name in ("db", "config", "markets", "neff", "valuation"):
            self.assertIn(name, G.first_party(), name)

    def test_a_dependency_is_not_allowed_even_an_unlisted_one(self):
        # The grep knew five names. This has to reject the sixth as well.
        for name in ("yfinance", "pandas", "requests", "polars", "httpx", "duckdb"):
            self.assertNotIn(name, G.known(), name)

    def test_tools_is_exempt_but_still_contributes_its_names(self):
        # tools/ta_runner.py is the bridge into the venv, so it may import from it; it is
        # not scanned. Its name is still first-party, so importing it is fine.
        scanned = [rel for rel, _ in G._files()]
        self.assertFalse([p for p in scanned if p.startswith("tools" + os.sep)], scanned)
        self.assertIn("ta_runner", G.first_party())


class TheRepoItself(unittest.TestCase):
    """Run the gate for real, so the suite fails before CI does."""

    def test_nothing_outside_tools_imports_a_dependency(self):
        bad = G.offenders()
        self.assertEqual(bad, [], "\n".join("%s:%s imports %s" % b for b in bad))

    def test_every_file_in_scope_parses(self):
        # offenders() reports a SyntaxError as a finding rather than raising, so this
        # would otherwise pass silently on a file it could not read.
        for rel, path in G._files():
            with open(path, encoding="utf-8") as fh:
                try:
                    ast.parse(fh.read(), filename=rel)
                except SyntaxError as e:
                    self.fail("%s: %s" % (rel, e))

    def test_the_scan_actually_covers_the_app(self):
        # A gate that silently scans nothing passes everything.
        scanned = [rel for rel, _ in G._files()]
        for expected in (os.path.join("app", "server.py"),
                         os.path.join("app", "yahoo_valuations.py"),
                         os.path.join("scripts", "check_clean.py"),
                         "run_tests.py"):
            self.assertIn(expected, scanned)
        self.assertGreater(len(scanned), 20, scanned)
