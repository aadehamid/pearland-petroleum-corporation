"""Verify CrossHair --report_all output against the reviewed PPC contract inventory.

Every checked module, function signature, precondition, postcondition, normalized
body digest, helper/constant digest, timeout, and allowed inconclusive broader
search is recorded in ``contracts.toml`` so removing or weakening a property
cannot silently lower the expected baseline.

A broader search that ends without a conclusion is never a proof (ADR-0098). A new allowed
entry needs a row in ``inconclusive_discharge`` that names a finite ``*_boundary`` property
in the same module, a test that checks the same property, and the reason. The entries that
predate this rule are pinned by digest in ``LEGACY_UNDISCHARGED_SHA256`` and cannot grow.
Their review is tracked in issue 251.
"""
from __future__ import annotations

import argparse
import ast
from copy import copy
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import tomllib

ROOT = Path(__file__).resolve().parents[2]
CROSSHAIR_DIR = Path(__file__).resolve().parent
DEFAULT_MANIFEST = CROSSHAIR_DIR / "contracts.toml"
CROSSHAIR_WITH = ("crosshair-tool==0.0.118", "z3-solver==5.5.0.0")
TIME_LIMIT = 600  # seconds per module invocation
_ALLOWED_MODULE_KEYS = frozenset({
    "timeout", "allow_inconclusive", "helpers_sha256", "functions", "body_hashes", "inconclusive_discharge",
})
# SHA-256 of the sorted allow_inconclusive names, one name per line, for each module whose
# exceptions predate the discharge rule. A module that is not listed here has no exception
# without a discharge row.
LEGACY_UNDISCHARGED_SHA256 = {
    "check_contracts": "f3c16fac153fd8f8a76dc094dcf3a2bb4f7341de006fbe15bd574679f4736ded",
    "check_j09_timeline": "25f7140c2b2009168983c6fb334f9139de160d2180eb12f77a18f5e0ff1b7bba",
    "check_j15_assay": "2787274250370b499229d366bc8470e43ba63e779bff71530b2748213aa7216c",
    "check_j16_resource_limits": "90b2697059b3bfd68df367092f89e497a2e130e28dc44e2d0e3c119d3188351f",
    "check_j19_ot": "5e822a451dd5d32f926a5471359943a0b7a7bad122e7cf0c86a57fe512f11868",
    "check_j20_ice": "787be1e2e87baf3124dfe4081863f1ae7cdd90887aa28d54afe9c6861bb1c2ca",
    "check_j21_fcc_balance": "2581eaf79ddf65722beed18cded55eeac0a243cc4e00af44586e3b31eb2111fe",
    "check_j22_phase_boundaries": "5dc7b0b16d76f44819dd540d4be02ab8021e1f7ce683b9d01ba2bfbc022c8436",
    "check_j23_crude_switch": "7157f074c71b9af405579fd607bf7a6f3b3c79b044cff0e333cedd74be517d6d",
}
# CrossHair executes pure Python. It cannot follow these C extensions (ADR-0090).
UNSUPPORTED_IMPORTS = frozenset({
    "casadi", "deltalake", "duckdb", "highspy", "numpy", "ortools", "pandas", "pyarrow", "scipy",
})
_SECONDARY_RE = re.compile(r"(tests/[A-Za-z0-9_/]+\.py)::([A-Za-z_][A-Za-z0-9_]*)\.(test_[A-Za-z0-9_]+)")


class Inconclusive(ValueError):
    """A search ended without a conclusion and no reviewed exception covers it."""


class Unsupported(ValueError):
    """The module uses something CrossHair cannot execute symbolically."""
_DIRECTIVE_RE = re.compile(r"#\s*crosshair\s*:", re.IGNORECASE)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class FunctionSpec:
    name: str
    signature: str
    clauses: tuple[str, ...]
    post_lines: tuple[int, ...]
    body_sha256: str


@dataclass(frozen=True)
class ModuleSpec:
    stem: str
    source: Path
    timeout: int
    allow_inconclusive: frozenset[str]
    helpers_sha256: str
    functions: tuple[FunctionSpec, ...]
    discharge: tuple[tuple[str, str, str, str], ...] = ()

    @property
    def discharged(self) -> frozenset[str]:
        return frozenset(row[0] for row in self.discharge)

    @property
    def module_name(self) -> str:
        return f"verification.crosshair.{self.stem}"

    @property
    def expected_posts(self) -> dict[int, str]:
        mapping: dict[int, str] = {}
        for fn in self.functions:
            for lineno in fn.post_lines:
                mapping[lineno] = fn.name
        return mapping


def _strip_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[1:]
    return body


def body_digest(node: ast.FunctionDef) -> str:
    """Return a Python-version-independent SHA-256 of a property function's body."""
    payload = "\n".join(ast.unparse(stmt) for stmt in _strip_docstring(node.body))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def helpers_digest(tree: ast.Module) -> str:
    """Return a SHA-256 of all non-prop_* top-level statements (helpers, constants, imports)."""
    parts: list[str] = []
    for stmt in _strip_docstring(tree.body):
        if isinstance(stmt, ast.FunctionDef) and stmt.name.startswith("prop_"):
            continue
        if isinstance(stmt, ast.FunctionDef):
            clean = copy(stmt)
            clean.body = _strip_docstring(stmt.body) or [ast.Pass()]
            parts.append(ast.unparse(clean))
        else:
            parts.append(ast.unparse(stmt))
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _parse_clause(text: str) -> tuple[str, str]:
    kind, sep, expression = text.partition(":")
    if not sep or kind not in ("pre", "post") or text.splitlines() != [text]:
        raise ValueError(f"unsupported contract clause: {text!r}")
    return kind, ast.unparse(ast.parse(expression.strip(), mode="eval"))


def _verify_function(
    source: str,
    tree: ast.Module,
    name: str,
    expected_entries: list[str],
    expected_body_sha: str,
) -> FunctionSpec:
    defs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    if len(defs) != 1:
        raise ValueError(f"expected exactly one top-level def {name}")
    if not isinstance(expected_entries, list) or len(expected_entries) < 2 or not all(
        isinstance(item, str) for item in expected_entries
    ):
        raise ValueError(f"expected [signature, clause, ...] for {name}")
    if not isinstance(expected_body_sha, str) or not _HEX64_RE.fullmatch(expected_body_sha):
        raise ValueError(f"expected 64-hex body_hashes entry for {name}")

    node = defs[0]
    signature, *expected_clauses = expected_entries
    reviewed = ast.parse(f"def {name}{signature}: pass").body
    actual = copy(node)
    actual.body = [ast.Pass()]
    if len(reviewed) != 1 or ast.unparse(actual) != ast.unparse(reviewed[0]):
        raise ValueError(f"signature changed for {name}")

    doc = ast.get_docstring(node, clean=False)
    if not doc or (doc + ".").splitlines() != (doc + ".").split("\n"):
        raise ValueError(f"missing contract or ambiguous line breaks for {name}")
    literal = node.body[0].value
    if not isinstance(literal, ast.Constant) or not isinstance(literal.value, str):
        raise ValueError(f"expected a string literal docstring for {name}")
    spelling = ast.get_source_segment(source, literal)
    if not spelling or spelling[:3] not in ('"""', "'''") or spelling != spelling[:3] + doc + spelling[:3]:
        raise ValueError(f"expected a plain triple-quoted docstring for {name}")

    found_clauses: list[tuple[str, str]] = []
    post_lines: list[int] = []
    for lineno, raw in enumerate(doc.split("\n"), literal.lineno):
        text = raw.strip()
        if not text:
            continue
        if not found_clauses and not re.match(r":?(?:pre|post|raises|inv)\b", text):
            continue
        clause = _parse_clause(text)
        found_clauses.append(clause)
        if clause[0] == "post":
            post_lines.append(lineno)

    parsed_expected = [_parse_clause(c) for c in expected_clauses]
    if not post_lines:
        raise ValueError(f"{name} has no postcondition")
    if found_clauses != parsed_expected:
        raise ValueError(f"missing, extra, or changed contract clauses for {name}")
    if len(set(found_clauses)) != len(found_clauses):
        raise ValueError(f"duplicate contract clauses in {name}")

    actual_body_sha = body_digest(node)
    if actual_body_sha != expected_body_sha:
        raise ValueError(f"property body changed for {name}: expected {expected_body_sha}, got {actual_body_sha}")

    return FunctionSpec(
        name=name,
        signature=signature,
        clauses=tuple(expected_clauses),
        post_lines=tuple(post_lines),
        body_sha256=actual_body_sha,
    )


def names_digest(names) -> str:
    return hashlib.sha256("\n".join(sorted(names)).encode("utf-8")).hexdigest()


_SKIPS = frozenset({"skip", "skipIf", "skipUnless", "expectedFailure", "skipTest", "SkipTest"})
# The files that name the tests the check script runs.
TEST_RUNNERS = ("scripts/check.sh", "scripts/verify_tests.py")


def _called_names(node: ast.AST) -> set[str]:
    """Names used as a decorator on ``node`` or called or raised inside it."""
    found = set()
    for item in ast.walk(node):
        target = item.func if isinstance(item, ast.Call) else item
        if isinstance(target, ast.Attribute):
            found.add(target.attr)
        elif isinstance(target, ast.Name):
            found.add(target.id)
    return found


def _secondary_problem(root: Path, reference: str) -> str:
    """Return why ``reference`` cannot serve as the second test, or an empty string.

    The rule reads these things and nothing else. The test is a method of a class that names
    ``TestCase`` as a base. No decorator on the class or the method, and no call in the method
    body, is named in ``_SKIPS``. The check script or its test runner names the test file.
    The rule does not read ``setUp`` methods or renamed imports, and it does not tell an active
    runner line from a comment. It refuses the plain ways to leave a test unexecuted. It does
    not show that the test runs or that it discharges the property. Review decides both for
    each new row.
    """
    match = _SECONDARY_RE.fullmatch(reference)
    if not match:
        return "is not written as tests/<file>.py::<Class>.<test_name>"
    path = root / match[1]
    if not path.is_file():
        return "does not exist"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if not (isinstance(node, ast.ClassDef) and node.name == match[2]):
            continue
        for item in node.body:
            if not (isinstance(item, ast.FunctionDef) and item.name == match[3]):
                continue
            bases = {base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "") for base in node.bases}
            if "TestCase" not in bases:
                return "is not a method of a unittest.TestCase class"
            decorators = {name for owner in (node, item) for decorator in owner.decorator_list
                          for name in _called_names(decorator)}
            if (decorators | _called_names(item)) & _SKIPS:
                return "is skipped or expected to fail"
            module = match[1][:-3].replace("/", ".")
            named = re.compile(rf"(?<![\w./])(?:{re.escape(match[1])}|{re.escape(module)})(?![\w])")
            if not any((root / runner).is_file() and named.search((root / runner).read_text(encoding="utf-8"))
                       for runner in TEST_RUNNERS):
                return f"is in a file that {' and '.join(TEST_RUNNERS)} do not name"
            return ""
    return "does not exist"


def _verify_discharge(stem: str, entry: dict, allow: frozenset[str], props: set[str],
                      legacy: dict[str, str], root: Path) -> tuple[tuple[str, str, str, str], ...]:
    """Require a boundary property, a second test and a reason for each new exception."""
    table = entry.get("inconclusive_discharge", {})
    if not isinstance(table, dict):
        raise ValueError(f"invalid inconclusive_discharge for {stem}")
    stray = sorted(set(table) - allow)
    if stray:
        raise ValueError(f"inconclusive_discharge entries not in allow_inconclusive for {stem}: {stray}")
    rows = []
    for name in sorted(table):
        row = table[name]
        if not isinstance(row, list) or len(row) != 3 or not all(isinstance(x, str) and x.strip() for x in row):
            raise ValueError(f"expected [boundary, secondary test, reason] for {stem}.{name}")
        boundary, secondary, reason = row
        if not boundary.endswith("_boundary") or boundary not in props:
            raise ValueError(f"{stem}.{name}: {boundary} is not a *_boundary property of this module")
        problem = _secondary_problem(root, secondary)
        if problem:
            raise ValueError(f"{stem}.{name}: secondary test {secondary} {problem}")
        rows.append((name, boundary, secondary, reason))
    undischarged = allow - set(table)
    if undischarged and legacy.get(stem) != names_digest(undischarged):
        raise ValueError(
            f"allow_inconclusive entries without a discharge row in {stem}: {sorted(undischarged)}"
        )
    return tuple(rows)


def local_import_closure(paths, root: Path = ROOT) -> list[str]:
    """Return ``paths`` and every repository file they import, directly or through another file.

    The gate row hashes these files, so a change to code under test makes a saved result stale.
    """
    seen: set[Path] = set()
    todo = [root / path for path in paths]
    while todo:
        current = todo.pop()
        if current in seen or not current.is_file():
            continue
        seen.add(current)
        package = current.parent
        try:
            tree = ast.parse(current.read_text(encoding="utf-8"), filename=str(current))
        except (SyntaxError, ValueError):
            continue  # The file is hashed, its imports cannot be read, and the inventory check reports the error.
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    folder = package
                    for _ in range(node.level - 1):
                        folder = folder.parent
                    prefix = ".".join(folder.relative_to(root).parts)
                    base = ".".join(part for part in (prefix, base) if part)
                names = [base] + [f"{base}.{alias.name}" for alias in node.names]
            else:
                continue
            for dotted in filter(None, names):
                parts = dotted.split(".")
                for depth in range(1, len(parts) + 1):
                    folder = root.joinpath(*parts[:depth])
                    todo.extend((folder.with_suffix(".py"), folder / "__init__.py"))
    return sorted(path.relative_to(root).as_posix() for path in seen)


def _reject_unsupported_imports(stem: str, tree: ast.Module) -> None:
    """Refuse a check module that itself imports a package CrossHair cannot execute symbolically.

    Only the module's own imports are read. Code under test may reach such a package through
    another file and still be checked on the paths that do not use it. A property that does
    need it fails or ends without a conclusion, and either result blocks the gate.
    """
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
    blocked = sorted(found & UNSUPPORTED_IMPORTS)
    if blocked:
        raise Unsupported(f"{stem} imports {blocked}, which CrossHair cannot execute symbolically")


def load_inventory(
    manifest: Path = DEFAULT_MANIFEST,
    crosshair_dir: Path = CROSSHAIR_DIR,
    *,
    legacy: dict[str, str] | None = None,
    root: Path = ROOT,
) -> list[ModuleSpec]:
    """Load and validate every CrossHair module entry against source files on disk."""
    if legacy is None:
        legacy = LEGACY_UNDISCHARGED_SHA256 if crosshair_dir.resolve() == CROSSHAIR_DIR.resolve() else {}
    with manifest.open("rb") as stream:
        raw = tomllib.load(stream)
    if not raw:
        raise ValueError(f"empty contract inventory: {manifest}")

    on_disk = {p.stem for p in crosshair_dir.glob("check_*.py")}
    listed = set(raw.keys())
    if on_disk != listed:
        missing = sorted(on_disk - listed)
        extra = sorted(listed - on_disk)
        raise ValueError(f"inventory mismatch: unlisted={missing}, missing_files={extra}")

    specs: list[ModuleSpec] = []
    for stem in sorted(raw):
        entry = raw[stem]
        if not isinstance(entry, dict):
            raise ValueError(f"invalid table for {stem}")
        unknown_keys = sorted(set(entry.keys()) - _ALLOWED_MODULE_KEYS)
        if unknown_keys:
            raise ValueError(f"unknown settings in {stem}: {unknown_keys}")
        if "timeout" not in entry:
            raise ValueError(f"missing explicit timeout for {stem}")
        timeout = entry["timeout"]
        if type(timeout) is not int or timeout <= 0:
            raise ValueError(f"invalid timeout for {stem}: {timeout!r}")

        expected_helpers_sha = entry.get("helpers_sha256")
        if not isinstance(expected_helpers_sha, str) or not _HEX64_RE.fullmatch(expected_helpers_sha):
            raise ValueError(f"missing or invalid helpers_sha256 for {stem}")

        allow_raw = entry.get("allow_inconclusive")
        if not isinstance(allow_raw, list) or not all(isinstance(x, str) for x in allow_raw):
            raise ValueError(f"invalid allow_inconclusive for {stem}")
        allow = frozenset(allow_raw)
        if len(allow) != len(allow_raw):
            raise ValueError(f"duplicate entry in allow_inconclusive for {stem}")
        bad_boundary = sorted(name for name in allow if name.endswith("_boundary"))
        if bad_boundary:
            raise ValueError(f"boundary checks cannot be allow_inconclusive in {stem}: {bad_boundary}")

        functions_map = entry.get("functions")
        body_hashes_map = entry.get("body_hashes")
        if not isinstance(functions_map, dict) or not functions_map:
            raise ValueError(f"missing functions table for {stem}")
        if not isinstance(body_hashes_map, dict) or set(body_hashes_map.keys()) != set(functions_map.keys()):
            raise ValueError(f"body_hashes mismatch for {stem}")

        source_path = (crosshair_dir / f"{stem}.py").resolve()
        source = source_path.read_text(encoding="utf-8")
        if _DIRECTIVE_RE.search(source):
            raise ValueError(f"unreviewed CrossHair directive found in {stem}.py")
        tree = ast.parse(source, filename=str(source_path))
        _reject_unsupported_imports(stem, tree)
        actual_helpers_sha = helpers_digest(tree)
        if actual_helpers_sha != expected_helpers_sha:
            raise ValueError(
                f"helper or constant changed in {stem}: expected {expected_helpers_sha}, got {actual_helpers_sha}"
            )

        actual_props = {n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("prop_")}
        listed_props = set(functions_map.keys())
        if actual_props != listed_props:
            raise ValueError(
                f"prop_* mismatch in {stem}: unlisted={sorted(actual_props - listed_props)}, "
                f"missing={sorted(listed_props - actual_props)}"
            )
        unknown_allow = sorted(allow - listed_props)
        if unknown_allow:
            raise ValueError(f"unknown allow_inconclusive entries in {stem}: {unknown_allow}")
        discharge = _verify_discharge(stem, entry, allow, listed_props, legacy, root)

        functions = tuple(
            _verify_function(source, tree, name, functions_map[name], body_hashes_map[name])
            for name in sorted(functions_map)
        )
        specs.append(
            ModuleSpec(
                stem=stem,
                source=source_path,
                timeout=timeout,
                allow_inconclusive=allow,
                helpers_sha256=actual_helpers_sha,
                functions=functions,
                discharge=discharge,
            )
        )
    return specs


def covers(expected: set[int] | frozenset[int], seen: list[int]) -> bool:
    """Require a nonempty one-to-one match between expected and seen lines."""
    return bool(expected) and len(seen) == len(expected) and set(seen) == expected


def summarize(
    output: str,
    expected: dict[int, str],
    filename: str = "check_contracts.py",
    *,
    expected_source: Path | None = None,
    allow_inconclusive: frozenset[str] = frozenset(),
    exit_code: int = 0,
    stderr: str = "",
) -> tuple[int, list[str]]:
    """Validate CrossHair --report_all output, exit code, and stderr."""
    if not expected:
        raise ValueError("No PPC postconditions found")
    if exit_code != 0:
        raise ValueError(f"CrossHair exited {exit_code}: {stderr.strip() or output.strip()}")
    if stderr.strip():
        raise ValueError(f"Unexpected CrossHair stderr diagnostic: {stderr.strip()}")

    results: dict[int, str] = {}
    seen_lines: list[int] = []
    if expected_source is not None:
        resolved = str(expected_source.resolve())
        pattern = re.compile(
            rf"{re.escape(resolved)}:([1-9][0-9]*): info: (Confirmed over all paths\.|Not confirmed\.)\n"
        )
    else:
        pattern = re.compile(
            rf"(?:.*[/\\])?{re.escape(filename)}:([1-9][0-9]*): info: (Confirmed over all paths\.|Not confirmed\.)\n"
        )

    for raw_line in output.splitlines(keepends=True):
        if not raw_line.strip():
            continue
        match = pattern.fullmatch(raw_line)
        if not match:
            raise ValueError(f"Unexpected or partial CrossHair output: {raw_line!r}")
        lineno = int(match[1])
        if lineno in results:
            raise ValueError(f"Duplicate CrossHair output for line {lineno}: {raw_line!r}")
        results[lineno] = match[2]
        seen_lines.append(lineno)

    if not covers(set(expected.keys()), seen_lines):
        raise ValueError(f"CrossHair result lines differ: {sorted(results.keys() ^ expected.keys())}")

    unresolved = sorted(expected[n] for n, status in results.items() if status == "Not confirmed.")
    for name in unresolved:
        if name.endswith("_boundary"):
            raise Inconclusive(f"Finite boundary check did not confirm: {name}")
        if name not in allow_inconclusive:
            raise Inconclusive(f"Unallowed inconclusive CrossHair check: {name}")
    return len(results) - len(unresolved), unresolved


def classify(exc: BaseException) -> str:
    """Name the ppc-verification/1 result for a check that did not pass."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return "TIMEOUT"
    if isinstance(exc, Unsupported):
        return "UNSUPPORTED"
    if isinstance(exc, Inconclusive):
        return "INCONCLUSIVE"
    return "failed"


def _record(status: str, reason: str, started_ns: int, modules: dict) -> None:
    """Add the CrossHair row to the gate report when check.sh runs every module."""
    target = os.environ.get("PPC_CHECK_REPORT")
    if not target:
        return
    from scripts import verification_report as evidence

    sources = sorted(p.relative_to(ROOT).as_posix() for p in CROSSHAIR_DIR.glob("check_*.py"))
    paths = sorted({*local_import_closure(sources), "verification/crosshair/contracts.toml",
                    "verification/crosshair/report.py", "scripts/check.sh"})
    evidence.record(
        Path(target), "crosshair", status=status, tool="CrossHair",
        version=CROSSHAIR_WITH[0].partition("==")[2], command=sys.orig_argv,
        inputs=evidence.input_hashes(paths), started_ns=started_ns, reason=reason,
        claims="Pure-Python contracts · bounded symbolic checks (ADR-0090)",
        packages=dict(item.split("==") for item in CROSSHAIR_WITH), modules=modules,
    )


def run_crosshair(spec: ModuleSpec) -> tuple[int, str, str]:
    """Run pinned CrossHair CLI with isolated bytecode cache and separate streams."""
    if spec.source.resolve().parent != CROSSHAIR_DIR.resolve():
        raise ValueError(f"Cannot execute CrossHair outside {CROSSHAIR_DIR}: {spec.source}")
    args = [
        "uv", "run", "--quiet", "--no-project", "--python", "3.12",
        "--with", CROSSHAIR_WITH[0],
        "--with", CROSSHAIR_WITH[1],
        "python", "-m", "crosshair", "check",
        "--report_all",
        f"--per_condition_timeout={spec.timeout}",
        spec.module_name,
    ]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    with tempfile.TemporaryDirectory() as cache:
        env["PYTHONPYCACHEPREFIX"] = cache
        proc = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, timeout=TIME_LIMIT)
    return (
        proc.returncode,
        proc.stdout.decode("utf-8").replace("\r\n", "\n"),
        proc.stderr.decode("utf-8").replace("\r\n", "\n"),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--all", action="store_true", help="Check all modules listed in contracts.toml")
    mode.add_argument("--check-inventory", action="store_true", help="Validate contracts.toml against source AST only")
    mode.add_argument("--stdin", action="store_true", help="Validate CrossHair output read from stdin (ADR-0090)")
    parser.add_argument("module", nargs="?", help="Single module stem to check (e.g. check_j29_delivery)")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = parser.parse_args(argv)

    if (args.all or args.check_inventory) and args.module:
        raise ValueError("Cannot combine --all or --check-inventory with a module name")

    started_ns = time.monotonic_ns()
    reporting = args.all and args.manifest.resolve() == DEFAULT_MANIFEST.resolve()
    try:
        specs = load_inventory(args.manifest, args.manifest.parent)
    except (ValueError, SyntaxError, OSError) as exc:
        if reporting:
            _record(classify(exc), str(exc), started_ns, {})
        raise
    if args.check_inventory:
        total_props = sum(len(s.functions) for s in specs)
        total_posts = sum(len(s.expected_posts) for s in specs)
        print(f"CrossHair inventory ok: {len(specs)} modules, {total_props} properties, {total_posts} postconditions.")
        return 0

    by_stem = {s.stem: s for s in specs}

    # Explicit --stdin, or legacy no-argument piped ADR-0090 invocation.
    # A positional module name always executes CrossHair unless --stdin is passed.
    if args.stdin or (not args.all and not args.module and not sys.stdin.isatty()):
        stem = args.module or "check_contracts"
        if stem not in by_stem:
            raise ValueError(f"Unknown CrossHair module: {stem}")
        spec = by_stem[stem]
        output = sys.stdin.read()
        print(output, end="", flush=True)
        confirmed, unresolved = summarize(
            output,
            spec.expected_posts,
            f"{spec.stem}.py",
            expected_source=spec.source,
            allow_inconclusive=spec.allow_inconclusive,
        )
        print(f"CrossHair: {confirmed} confirmed, {len(unresolved)} inconclusive")
        for name in unresolved:
            print(f"  Inconclusive: {name}")
        return 0

    if args.all:
        selected = specs
    elif args.module:
        if args.module not in by_stem:
            raise ValueError(f"Unknown CrossHair module: {args.module}")
        selected = [by_stem[args.module]]
    else:
        raise ValueError("Specify --all, --check-inventory, --stdin, or a module stem")

    if args.manifest.resolve().parent != CROSSHAIR_DIR.resolve():
        raise ValueError(f"Execution mode requires manifest inside {CROSSHAIR_DIR}")

    total_confirmed = 0
    total_inconclusive = 0
    modules: dict[str, dict] = {}
    for spec in selected:
        expected = spec.expected_posts
        print(f"Checking {spec.module_name} ({len(expected)} postconditions, timeout={spec.timeout}s)", flush=True)
        try:
            code, stdout, stderr = run_crosshair(spec)
            print(stdout, end="", flush=True)
            confirmed, unresolved = summarize(
                stdout,
                expected,
                f"{spec.stem}.py",
                expected_source=spec.source,
                allow_inconclusive=spec.allow_inconclusive,
                exit_code=code,
                stderr=stderr,
            )
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            if reporting:
                _record(classify(exc), f"{spec.stem}: {exc}", started_ns, modules)
            raise
        print(f"  ok  {spec.stem}: {confirmed} confirmed, {len(unresolved)} allowed inconclusive", flush=True)
        for name in unresolved:
            print(f"      allowed inconclusive: {name}", flush=True)
        modules[spec.stem] = {
            "confirmed": confirmed,
            "discharged_inconclusive": sorted(set(unresolved) & spec.discharged),
            "legacy_inconclusive": sorted(set(unresolved) - spec.discharged),
        }
        total_confirmed += confirmed
        total_inconclusive += len(unresolved)

    print(
        f"CrossHair total: {total_confirmed} confirmed, {total_inconclusive} allowed inconclusive "
        f"across {len(selected)} modules."
    )
    if reporting:
        note = ""
        if total_inconclusive:
            note = (f"{total_inconclusive} allowed searches ended without a conclusion. "
                    "They are not proofs and other tests cover them.")
        _record("passed", note, started_ns, modules)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, SyntaxError, OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"CrossHair check failed: {exc}")
