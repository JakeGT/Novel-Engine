"""Deterministic AI slop scanner aligned with docs/slop-catalog/.

Dependency-free (Python standard library only) AST + pattern scanner that checks
Python (`backend/`, `connector/`, `gpu_service/`, `tests/`), TypeScript/TSX, and
CSS (`frontend/src/`) for high-signal AI slop patterns.

Usage:
    uv run --locked python -m scripts.ci.slop_scan          # hard-gate rules only (CI)
    uv run --locked python -m scripts.ci.slop_scan --audit  # hard + advisory report
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY_APP_DIRS = ("backend", "connector", "gpu_service", "scripts")
PY_TEST_DIR = "tests"
FRONTEND_SRC = Path("frontend/src")

# CLI entrypoints where stdout print() is part of the user interface.
PRINT_ALLOW_PREFIXES = (
    "backend/devtools/",
    "backend/migrate.py",
    "connector/",
    "scripts/",
)


@dataclass(frozen=True)
class Finding:
    severity: str  # "hard" | "advisory"
    rule_id: str
    path: str
    line: int
    message: str


def _iter_files(rel_dirs: tuple[str, ...], suffixes: tuple[str, ...]) -> list[Path]:
    out: list[Path] = []
    for rel in rel_dirs:
        base = ROOT / rel
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix not in suffixes:
                continue
            parts = set(path.parts)
            if "__pycache__" in parts or "node_modules" in parts or "dist" in parts:
                continue
            out.append(path)
    return out


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _is_protocol_or_abc(node: ast.ClassDef) -> bool:
    for base in node.bases:
        name = _dotted_name(base)
        if name.endswith(("Protocol", "ABC", "ABCMeta")):
            return True
    return False


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _is_empty_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and node.value in (None, "", 0, False):
        return True
    if isinstance(node, ast.List) and not node.elts:
        return True
    if isinstance(node, ast.Dict) and not node.keys:
        return True
    if isinstance(node, ast.Tuple) and not node.elts:
        return True
    if isinstance(node, ast.Set) and not node.elts:
        return True
    return False


def _is_noop_body(stmts: list[ast.stmt]) -> bool:
    if len(stmts) != 1:
        return False
    only = stmts[0]
    if isinstance(only, ast.Pass):
        return True
    return (
        isinstance(only, ast.Expr)
        and isinstance(only.value, ast.Constant)
        and only.value.value is Ellipsis
    )


def _is_rethrow_only(stmts: list[ast.stmt]) -> bool:
    return len(stmts) == 1 and isinstance(stmts[0], ast.Raise) and stmts[0].exc is None


def _is_broad_exception_type(exc_type: ast.AST | None) -> bool:
    if exc_type is None:
        return True
    if isinstance(exc_type, ast.Name):
        return exc_type.id in ("Exception", "BaseException")
    if isinstance(exc_type, ast.Tuple):
        return any(_is_broad_exception_type(elt) for elt in exc_type.elts)
    return False


def _if_chain_length(node: ast.If) -> tuple[int, int]:
    """Return (same-var equality count, same-var isinstance count) across an if/elif chain."""
    eq_targets: Counter[str] = Counter()
    isinstance_targets: Counter[str] = Counter()
    cur: ast.AST | None = node
    while isinstance(cur, ast.If):
        test = cur.test
        if (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and isinstance(test.ops[0], (ast.Eq, ast.Is))
            and len(test.comparators) == 1
            and isinstance(test.comparators[0], (ast.Constant, ast.Attribute))
        ):
            lhs = _dotted_name(test.left)
            if lhs:
                eq_targets[lhs] += 1
        elif (
            isinstance(test, ast.Call)
            and _dotted_name(test.func) == "isinstance"
            and len(test.args) == 2
        ):
            lhs = _dotted_name(test.args[0])
            if lhs:
                isinstance_targets[lhs] += 1
        cur = cur.orelse[0] if len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If) else None
    max_eq = max(eq_targets.values(), default=0)
    max_is = max(isinstance_targets.values(), default=0)
    return max_eq, max_is


def _max_nesting(node: ast.AST, depth: int = 0) -> int:
    best = depth
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        inc = (
            1
            if isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.Try))
            else 0
        )
        best = max(best, _max_nesting(child, depth + inc))
    return best


def _is_chained_dict_get(node: ast.Call) -> bool:
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == "get"):
        return False
    inner = node.func.value
    if not (
        isinstance(inner, ast.Call)
        and isinstance(inner.func, ast.Attribute)
        and inner.func.attr == "get"
    ):
        return False
    return len(inner.args) >= 2 and isinstance(inner.args[1], ast.Dict) and not inner.args[1].keys


def _scan_python_app(path: Path) -> list[Finding]:
    rel = _rel(path)
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    findings: list[Finding] = []
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as exc:
        return [Finding("hard", "SLOP-SYNTAX", rel, exc.lineno or 1, f"Syntax error: {exc}")]

    if len(lines) > 800:
        findings.append(
            Finding("advisory", "SLOP-034", rel, 1, f"Large module ({len(lines)} lines > 800)")
        )

    # Line-level comment & suppression checks
    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        if re.search(r"#\s*type:\s*ignore\s*(?:#.*)?$", line):
            findings.append(
                Finding("hard", "SLOP-011", rel, lineno, "Bare '# type: ignore' without error code")
            )
        if re.search(r"#\s*noqa\s*(?:#.*)?$", line):
            findings.append(
                Finding("hard", "SLOP-011", rel, lineno, "Bare '# noqa' without rule code")
            )
        if re.search(r"#\s*(TODO|FIXME|XXX|HACK)\b", line):
            findings.append(
                Finding("advisory", "SLOP-028", rel, lineno, f"Orphan placeholder: {stripped[:80]}")
            )
        if stripped.startswith("#") and re.search(
            r"\b(previously|as requested|per user|fixed bug|was crashing|no longer needed)\b",
            stripped,
            re.IGNORECASE,
        ):
            findings.append(
                Finding(
                    "advisory", "SLOP-069", rel, lineno, f"Meta/changelog comment: {stripped[:80]}"
                )
            )
        if stripped.startswith("#") and re.search(r"[=-]{15,}", stripped):
            findings.append(
                Finding("advisory", "SLOP-070", rel, lineno, "Decorative ASCII banner comment")
            )

    # Track parent map so we know Protocol/ABC & AsyncFunctionDef context
    parent: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node

    def _in_abstract_class(n: ast.AST) -> bool:
        cur = parent.get(n)
        while cur is not None:
            if isinstance(cur, ast.ClassDef) and _is_protocol_or_abc(cur):
                return True
            cur = parent.get(cur)
        return False

    def _in_async_fn(n: ast.AST) -> bool:
        cur = parent.get(n)
        while cur is not None:
            if isinstance(cur, ast.AsyncFunctionDef):
                return True
            if isinstance(cur, ast.FunctionDef):
                return False
            cur = parent.get(cur)
        return False

    has_main_guard = any(
        isinstance(stmt, ast.If)
        and isinstance(stmt.test, ast.Compare)
        and isinstance(stmt.test.left, ast.Name)
        and stmt.test.left.id == "__name__"
        for stmt in tree.body
    )

    def _in_cli_main(n: ast.AST) -> bool:
        if not has_main_guard:
            return False
        cur = parent.get(n)
        while cur is not None:
            if isinstance(cur, ast.FunctionDef) and cur.name == "main":
                return True
            cur = parent.get(cur)
        return False

    for node in ast.walk(tree):
        # SLOP-001 / SLOP-002 / SLOP-003 / SLOP-005
        if isinstance(node, ast.ExceptHandler):
            if node.type is None:
                findings.append(
                    Finding("hard", "SLOP-001", rel, node.lineno, "Bare 'except:' clause")
                )
            elif _is_rethrow_only(node.body):
                try_parent = parent.get(node)
                is_pass_through_guard = (
                    isinstance(try_parent, ast.Try)
                    and node in try_parent.handlers
                    and try_parent.handlers.index(node) < len(try_parent.handlers) - 1
                    and any(
                        not _is_rethrow_only(h.body)
                        for h in try_parent.handlers[try_parent.handlers.index(node) + 1 :]
                    )
                )
                if not is_pass_through_guard:
                    findings.append(
                        Finding(
                            "hard",
                            "SLOP-005",
                            rel,
                            node.lineno,
                            "Redundant try/except handler that only rethrows",
                        )
                    )
            elif _is_broad_exception_type(node.type):
                if _is_noop_body(node.body):
                    findings.append(
                        Finding(
                            "hard",
                            "SLOP-002",
                            rel,
                            node.lineno,
                            "Broad 'except Exception: pass' swallows all errors silently",
                        )
                    )
                elif (
                    len(node.body) == 1
                    and isinstance(node.body[0], ast.Return)
                    and (node.body[0].value is None or _is_empty_literal(node.body[0].value))
                ):
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-003",
                            rel,
                            node.lineno,
                            "Broad 'except Exception' returns empty/None fallback silently",
                        )
                    )

        # SLOP-045 Mutable defaults
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for default in list(node.args.defaults) + [
                d for d in node.args.kw_defaults if d is not None
            ]:
                if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                    findings.append(
                        Finding(
                            "hard",
                            "SLOP-045",
                            rel,
                            node.lineno,
                            f"Mutable default argument in '{node.name}'",
                        )
                    )

            # SLOP-027 NotImplementedError in non-abstract function
            if not _in_abstract_class(node):
                for stmt in node.body:
                    if isinstance(stmt, ast.Raise) and isinstance(stmt.exc, (ast.Name, ast.Call)):
                        exc_name = (
                            _dotted_name(stmt.exc.func)
                            if isinstance(stmt.exc, ast.Call)
                            else _dotted_name(stmt.exc)
                        )
                        if exc_name == "NotImplementedError":
                            # Allow abstract base methods decorated with @abstractmethod or base classes
                            decs = {_dotted_name(d) for d in node.decorator_list}
                            if "abstractmethod" not in decs and "abc.abstractmethod" not in decs:
                                findings.append(
                                    Finding(
                                        "advisory",
                                        "SLOP-027",
                                        rel,
                                        stmt.lineno,
                                        f"NotImplementedError in '{node.name}'",
                                    )
                                )

            # SLOP-034 / SLOP-035 Long function or deep nesting
            span = (node.end_lineno or node.lineno) - node.lineno + 1
            if span > 120:
                findings.append(
                    Finding(
                        "advisory",
                        "SLOP-034",
                        rel,
                        node.lineno,
                        f"Long function '{node.name}' ({span} lines > 120)",
                    )
                )
            nest = _max_nesting(node)
            if nest > 5:
                findings.append(
                    Finding(
                        "advisory",
                        "SLOP-035",
                        rel,
                        node.lineno,
                        f"Deep nesting ({nest} levels) in '{node.name}'",
                    )
                )

            # SLOP-025 Unreachable code after terminal statement
            for idx, stmt in enumerate(node.body[:-1]):
                if isinstance(stmt, (ast.Return, ast.Raise)):
                    findings.append(
                        Finding(
                            "hard",
                            "SLOP-025",
                            rel,
                            node.body[idx + 1].lineno,
                            f"Unreachable statement in '{node.name}'",
                        )
                    )
                    break

        # SLOP-046 range(len(...))
        if isinstance(node, ast.For) and isinstance(node.iter, ast.Call):
            if (
                _dotted_name(node.iter.func) == "range"
                and len(node.iter.args) == 1
                and isinstance(node.iter.args[0], ast.Call)
                and _dotted_name(node.iter.args[0].func) == "len"
            ):
                findings.append(
                    Finding(
                        "hard",
                        "SLOP-046",
                        rel,
                        node.lineno,
                        "C-style 'for i in range(len(...))' loop; use direct iteration or enumerate()",
                    )
                )

        # SLOP-025 Constant condition (allow `if TYPE_CHECKING:` and `while True:`)
        if isinstance(node, ast.If) and isinstance(node.test, ast.Constant):
            findings.append(
                Finding(
                    "hard",
                    "SLOP-025",
                    rel,
                    node.lineno,
                    f"Constant condition 'if {node.test.value!r}:'",
                )
            )

        # SLOP-036 / SLOP-037 Dispatch ladders (only check chain heads)
        if isinstance(node, ast.If):
            p = parent.get(node)
            if not (isinstance(p, ast.If) and len(p.orelse) == 1 and p.orelse[0] is node):
                eq_n, is_n = _if_chain_length(node)
                if eq_n >= 5:
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-036",
                            rel,
                            node.lineno,
                            f"Repetitive if/elif equality dispatch ladder ({eq_n} branches)",
                        )
                    )
                if is_n >= 5:
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-037",
                            rel,
                            node.lineno,
                            f"Repetitive isinstance() dispatch ladder ({is_n} branches)",
                        )
                    )

        # Calls: print(), chained .get({}, {}).get(), blocking in async, naive datetime, getattr
        if isinstance(node, ast.Call):
            fn_name = _dotted_name(node.func)
            if (
                fn_name == "print"
                and not rel.startswith(PRINT_ALLOW_PREFIXES)
                and not _in_cli_main(node)
            ):
                findings.append(
                    Finding(
                        "hard",
                        "SLOP-026",
                        rel,
                        node.lineno,
                        "Leftover print() in non-CLI module; use structured logging or remove",
                    )
                )
            if _is_chained_dict_get(node):
                findings.append(
                    Finding(
                        "advisory",
                        "SLOP-047",
                        rel,
                        node.lineno,
                        "Chained dict.get(..., {}).get(...) hides schema gaps",
                    )
                )
            if _in_async_fn(node) and fn_name in (
                "time.sleep",
                "socket.getaddrinfo",
                "requests.get",
                "requests.post",
                "requests.put",
                "requests.delete",
                "urllib.request.urlopen",
            ):
                findings.append(
                    Finding(
                        "hard",
                        "SLOP-048",
                        rel,
                        node.lineno,
                        f"Blocking call '{fn_name}' directly inside async def",
                    )
                )
            if fn_name == "datetime.utcnow" or (
                fn_name == "datetime.now" and not node.args and not node.keywords
            ):
                findings.append(
                    Finding(
                        "hard",
                        "SLOP-052",
                        rel,
                        node.lineno,
                        f"Naive datetime call '{fn_name}()'; use timezone-aware utcnow()",
                    )
                )
            if fn_name in ("eval", "exec", "pickle.loads", "pickle.load"):
                findings.append(
                    Finding(
                        "hard",
                        "SLOP-075",
                        rel,
                        node.lineno,
                        f"Unsafe dynamic execution/deserialization call '{fn_name}'",
                    )
                )

    return findings


def _scan_python_tests(path: Path) -> list[Finding]:
    rel = _rel(path)
    text = path.read_text(encoding="utf-8")
    findings: list[Finding] = []
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError:
        return findings

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            for dec in node.decorator_list:
                dec_name = _dotted_name(dec.func if isinstance(dec, ast.Call) else dec)
                if dec_name in ("pytest.mark.skip", "mark.skip", "unittest.skip"):
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-084",
                            rel,
                            dec.lineno,
                            f"Unconditionally skipped test '{node.name}'",
                        )
                    )
            # Check for `assert True` / `assert 1 == 1` tautology
            has_check = False
            for sub in ast.walk(node):
                if isinstance(sub, ast.Assert):
                    has_check = True
                    if isinstance(sub.test, ast.Constant) and sub.test.value is True:
                        findings.append(
                            Finding(
                                "hard",
                                "SLOP-080",
                                rel,
                                sub.lineno,
                                f"Tautological 'assert True' in '{node.name}'",
                            )
                        )
                    elif (
                        isinstance(sub.test, ast.Compare)
                        and len(sub.test.ops) == 1
                        and isinstance(sub.test.ops[0], ast.Eq)
                        and len(sub.test.comparators) == 1
                        and isinstance(sub.test.left, ast.Name)
                        and isinstance(sub.test.comparators[0], ast.Name)
                        and sub.test.left.id == sub.test.comparators[0].id
                    ):
                        findings.append(
                            Finding(
                                "hard",
                                "SLOP-080",
                                rel,
                                sub.lineno,
                                f"Self-comparison assertion in '{node.name}'",
                            )
                        )
                elif isinstance(sub, ast.Call):
                    cname = _dotted_name(sub.func)
                    if cname == "time.sleep":
                        findings.append(
                            Finding(
                                "advisory",
                                "SLOP-083",
                                rel,
                                sub.lineno,
                                f"time.sleep() inside test '{node.name}'; prefer condition polling or fake clock",
                            )
                        )
                    if any(
                        tok in cname
                        for tok in (
                            "raises",
                            "warns",
                            "fail",
                            "assert",
                            "check",
                            "verify",
                            "expect",
                        )
                    ):
                        has_check = True
            if not has_check:
                findings.append(
                    Finding(
                        "advisory",
                        "SLOP-081",
                        rel,
                        node.lineno,
                        f"Test '{node.name}' has no direct assert/raises call (check helper delegation)",
                    )
                )
    return findings


def _scan_frontend() -> list[Finding]:
    findings: list[Finding] = []
    css_files = _iter_files((FRONTEND_SRC.as_posix(),), (".css",))
    defined_vars: set[str] = set()
    css_contents: list[tuple[str, str]] = []
    for css_file in css_files:
        css_text = css_file.read_text(encoding="utf-8")
        css_contents.append((_rel(css_file), css_text))
        defined_vars.update(re.findall(r"(--[a-zA-Z0-9_-]+)\s*:", css_text))
    for css_rel, css_text in css_contents:
        for lineno, line in enumerate(css_text.splitlines(), start=1):
            for match in re.finditer(r"var\((--[a-zA-Z0-9_-]+)(?:\s*,|\))", line):
                var_name = match.group(1)
                if var_name not in defined_vars and "," not in match.group(0):
                    findings.append(
                        Finding(
                            "hard",
                            "SLOP-063",
                            css_rel,
                            lineno,
                            f"Undefined CSS variable 'var({var_name})'",
                        )
                    )

    ts_files = _iter_files((FRONTEND_SRC.as_posix(),), (".ts", ".tsx"))
    for path in ts_files:
        rel = _rel(path)
        if rel == "frontend/src/api/schema.ts":
            continue
        is_test = ".test." in path.name or "/test/" in rel
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()

        if not is_test and len(lines) > 650:
            findings.append(
                Finding(
                    "advisory", "SLOP-034", rel, 1, f"Large TS/TSX file ({len(lines)} lines > 650)"
                )
            )

        for lineno, line in enumerate(lines, start=1):
            if re.search(r"@ts-ignore\b|@ts-nocheck\b", line):
                findings.append(
                    Finding("hard", "SLOP-011", rel, lineno, "Unexplained @ts-ignore / @ts-nocheck")
                )
            if not is_test:
                if re.search(r"\bas\s+any\b", line):
                    findings.append(
                        Finding("hard", "SLOP-010", rel, lineno, "Unsafe 'as any' type assertion")
                    )
                if re.search(r"\bas\s+unknown\s+as\b", line):
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-010",
                            rel,
                            lineno,
                            "Double cast 'as unknown as' bypasses type safety",
                        )
                    )
                if "dangerouslySetInnerHTML" in line:
                    findings.append(
                        Finding(
                            "hard",
                            "SLOP-075",
                            rel,
                            lineno,
                            "dangerouslySetInnerHTML XSS surface",
                        )
                    )
                if re.search(r"\bconsole\.(log|debug)\s*\(", line):
                    findings.append(
                        Finding(
                            "hard",
                            "SLOP-026",
                            rel,
                            lineno,
                            "Leftover console.log/debug in production frontend code",
                        )
                    )
                if re.search(r"catch\s*(?:\([^)]*\))?\s*\{\s*\}", line):
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-002",
                            rel,
                            lineno,
                            "Empty catch {} block silently swallows error",
                        )
                    )
                if (
                    rel != "frontend/src/api/client.ts"
                    and re.search(r"(?<![.\w])fetch\s*\(", line)
                    and "window.fetch" not in line
                ):
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-060",
                            rel,
                            lineno,
                            "Direct fetch() outside frontend/src/api/client.ts",
                        )
                    )
                if re.search(r"confirmed_tokens\s*:\s*\d+", line):
                    findings.append(
                        Finding(
                            "hard",
                            "SLOP-078",
                            rel,
                            lineno,
                            "Hardcoded confirmed_tokens bypasses author spend confirmation",
                        )
                    )
                if re.search(r"<(div|span|li|p)\b[^>]*onClick=", line):
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-064",
                            rel,
                            lineno,
                            "Non-semantic clickable element (<div/span/li/p onClick>); prefer <button>",
                        )
                    )
                if "style={{" in line:
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-062",
                            rel,
                            lineno,
                            "Inline style={{...}}; prefer CSS class/design token if static",
                        )
                    )
                if re.search(r"\bkey=\{(i|idx|index)\}", line):
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-059",
                            rel,
                            lineno,
                            "Array index used as React key",
                        )
                    )
                if "exhaustive-deps" in line:
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-055",
                            rel,
                            lineno,
                            "Suppressed react-hooks/exhaustive-deps",
                        )
                    )
                for match in re.finditer(r"var\((--[a-zA-Z0-9_-]+)(?:\s*,|\))", line):
                    var_name = match.group(1)
                    if defined_vars and var_name not in defined_vars and "," not in match.group(0):
                        findings.append(
                            Finding(
                                "hard",
                                "SLOP-063",
                                rel,
                                lineno,
                                f"Undefined CSS variable 'var({var_name})'",
                            )
                        )
            else:
                if re.search(r"\b(it|test|describe)\.skip\s*\(", line):
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-084",
                            rel,
                            lineno,
                            "Skipped frontend test",
                        )
                    )
    return findings


def scan_repository() -> list[Finding]:
    findings: list[Finding] = []
    for path in _iter_files(PY_APP_DIRS, (".py",)):
        findings.extend(_scan_python_app(path))
    for path in _iter_files((PY_TEST_DIR,), (".py",)):
        findings.extend(_scan_python_tests(path))
    findings.extend(_scan_frontend())
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan repository for AI slop patterns.")
    parser.add_argument(
        "--audit",
        action="store_true",
        help="include advisory maintainability findings alongside hard-gate rules",
    )
    parser.add_argument(
        "--rule",
        default=None,
        help="filter output to one rule ID prefix (e.g. SLOP-002)",
    )
    args = parser.parse_args(argv)

    all_findings = scan_repository()
    if args.rule:
        all_findings = [f for f in all_findings if f.rule_id.startswith(args.rule)]

    hard = [f for f in all_findings if f.severity == "hard"]
    advisory = [f for f in all_findings if f.severity == "advisory"]

    if args.audit:
        by_rule: dict[str, list[Finding]] = defaultdict(list)
        for item in all_findings:
            by_rule[f"{item.severity.upper()} {item.rule_id}"].append(item)
        print(f"Slop audit: {len(hard)} hard, {len(advisory)} advisory findings")
        for key in sorted(by_rule):
            print(f"\n=== {key} ({len(by_rule[key])}) ===")
            for item in by_rule[key][:40]:
                print(f"  {item.path}:{item.line}: {item.message}")
            if len(by_rule[key]) > 40:
                print(f"  ... and {len(by_rule[key]) - 40} more")
    elif hard:
        print(f"Slop scan failed: {len(hard)} hard finding(s):", file=sys.stderr)
        for item in hard:
            print(f"  [{item.rule_id}] {item.path}:{item.line}: {item.message}", file=sys.stderr)
    else:
        print(f"Slop scan clean (0 hard findings; {len(advisory)} advisory notes with --audit)")

    return 1 if hard else 0


if __name__ == "__main__":
    raise SystemExit(main())
