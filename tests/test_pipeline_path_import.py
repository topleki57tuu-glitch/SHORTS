"""
Regression: pipeline.py used a bare `Path(...)` symbol inside the
B-roll fetch try-block (typewriter fallback dir) without importing it,
which raised `NameError: name 'Path' is not defined` at runtime.
The except-clause swallowed the error as 'scene keywords failed' and
the whole video was retried with 0 backgrounds.

This test compiles pipeline.py and inspects the AST for any reference
to a bare `Path` symbol that isn't imported. We allow the locally
qualified `_PathTW` / `_P` aliases used elsewhere in the file.
"""
from __future__ import annotations

import ast
from pathlib import Path

PIPELINE = Path(__file__).resolve().parent.parent / "core" / "pipeline.py"


def _collect_imported_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for n in node.names:
                names.add(n.asname or n.name)
        elif isinstance(node, ast.Import):
            for n in node.names:
                names.add(n.asname or n.name.split(".")[0])
    return names


def test_pipeline_compiles_cleanly():
    src = PIPELINE.read_text(encoding="utf-8")
    # Will raise SyntaxError if the file is broken.
    compile(src, str(PIPELINE), "exec")


def test_no_unimported_path_reference():
    """If `Path(` appears, then `Path` (or the explicit alias used at
    that callsite) must be imported in some scope. Walks the AST and
    rejects any *module-level* unresolved `Path` Name node — function-
    local imports of `Path as <alias>` are allowed."""
    src = PIPELINE.read_text(encoding="utf-8")
    tree = ast.parse(src)
    module_imports = _collect_imported_names(tree)

    # If `Path` is imported at module level we're fine; nothing more
    # to verify (any callsite resolves it).
    if "Path" in module_imports:
        return

    # Otherwise: every `Path(...)` callsite must live in a function
    # whose body imports `Path` (possibly aliased). We scan each
    # FunctionDef / AsyncFunctionDef.
    funcs = [
        n for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]

    # Build set of (start, end) line ranges of functions whose body
    # locally imports a `Path` symbol (any alias).
    safe_ranges: list[tuple[int, int]] = []
    for f in funcs:
        local_path_aliases: set[str] = set()
        for sub in ast.walk(f):
            if isinstance(sub, ast.ImportFrom) and sub.module == "pathlib":
                for n in sub.names:
                    if n.name == "Path":
                        local_path_aliases.add(n.asname or "Path")
        if local_path_aliases:
            safe_ranges.append((f.lineno, f.end_lineno or f.lineno))

    # Find every reference to bare `Path` outside of safe ranges.
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "Path":
            ln = node.lineno
            in_safe = any(s <= ln <= e for s, e in safe_ranges)
            if not in_safe:
                offenders.append(ln)

    assert not offenders, (
        f"pipeline.py uses bare `Path` at line(s) {offenders} but never "
        f"imports `Path` at module scope nor in the enclosing function. "
        f"Use a local alias (`from pathlib import Path as _PathXY`) or "
        f"add a top-level import."
    )
