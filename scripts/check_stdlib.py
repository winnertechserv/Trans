"""The standard-library gate: does anything outside tools/ import a dependency?

Trans claims to run on a bare Python with nothing installed. That claim is only worth
making if something checks it, and this is the thing that checks it.

It parses each file and looks at its import statements. The gate it replaces was a grep
for five known package names, which had two holes in opposite directions. It missed any
dependency nobody had thought to list — `import polars` would have sailed through — and
it flagged text that is not an import at all, because a grep cannot tell a statement
from a string that happens to contain one. `app/yahoo_valuations.py` carries the source
of a worker it runs in the TradingAgents virtualenv, as a string, and that string says
`import yfinance` because that is what it is for: the dependency lives in the other
interpreter, which is the whole point of shelling out to it. The grep read the string
and failed the build.

So the rule here is about imports this interpreter would actually perform:

    import yfinance             flagged — the module needs it to run
    exec(src) where src says    not flagged — src runs somewhere else
    __import__("yfinance")      flagged — an import spelled as a call is still an import

A module counts as fine if it is in this interpreter's standard library or is a file in
this repo. Everything else is a dependency, named with its file and line. `tools/` is
exempt: ta_runner.py is the bridge into the TradingAgents venv and is expected to import
from it.

    python3 scripts/check_stdlib.py          check, print, exit 1 if anything is found
"""
# SPDX-License-Identifier: Apache-2.0
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The same scope the CI step has always had. tools/ is deliberately absent: it exists to
# reach into a virtualenv that does have dependencies.
SCOPE = ("app", "scripts", "samples", "")
EXEMPT = ("tools",)

# An import spelled as a function call. Not reachable by reading import statements, and
# invisible to the grep this replaces, so it is worth naming explicitly.
DYNAMIC = {"__import__", "import_module"}


def _files():
    """Every .py file in scope, as (repo-relative path, absolute path)."""
    out = []
    for part in SCOPE:
        base = os.path.join(ROOT, part) if part else ROOT
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            if name.endswith(".py"):
                rel = os.path.join(part, name) if part else name
                out.append((rel, os.path.join(base, name)))
    return out


def first_party():
    """Module names that resolve to a file in this repo.

    app/*.py import each other by bare name — `import db` — because every entry point
    puts its own directory on sys.path first. Those are ours, not dependencies.
    """
    names = set()
    for part in SCOPE + EXEMPT:
        base = os.path.join(ROOT, part) if part else ROOT
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            full = os.path.join(base, name)
            if name.endswith(".py"):
                names.add(name[:-3])
            elif os.path.isdir(full) and os.path.exists(
                    os.path.join(full, "__init__.py")):
                names.add(name)
    return names


def known():
    """Everything a module here is allowed to import."""
    return (set(sys.stdlib_module_names) | set(sys.builtin_module_names)
            | first_party() | {"__future__"})


def imports(tree):
    """(module, line) for every import this file performs, however it is spelled."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                found.append((a.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            # A relative import (`from . import x`) has no module name to resolve and is
            # ours by construction.
            if node.level == 0 and node.module:
                found.append((node.module, node.lineno))
        elif isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
            if name in DYNAMIC and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found.append((arg.value, node.lineno))
    return found


def offenders():
    """[(path, line, module)] — imports of something that is neither stdlib nor ours."""
    ok, bad = known(), []
    for rel, path in _files():
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError as e:
            bad.append((rel, e.lineno or 0, "could not be parsed: %s" % e.msg))
            continue
        for mod, line in imports(tree):
            top = mod.split(".")[0]
            if top and top not in ok:
                bad.append((rel, line, mod))
    return bad


def main():
    bad = offenders()
    if bad:
        for rel, line, mod in bad:
            print("%s:%s: imports %s" % (rel, line, mod))
        print()
        print("app/, scripts/, samples/ and the root must be standard-library only.")
        print("A dependency belongs in tools/, reached as a subprocess.")
        return 1
    n = len(_files())
    print("clean — %d files outside tools/ import nothing but the standard library"
          % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
