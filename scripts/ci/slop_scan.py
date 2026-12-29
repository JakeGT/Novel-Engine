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

from scripts.ci._slop_frontend import (
    FETCH_ALLOWLIST,
    FRONTEND_SRC,
    scan_css_files,
)
from scripts.ci._slop_frontend import (
    scan_ts_source as _scan_ts_source_impl,
)
from scripts.ci._slop_tests import (
    scan_python_test_source as _scan_python_test_source_impl,
)

ROOT = Path(__file__).resolve().parents[2]
PY_APP_DIRS = ("backend", "connector", "gpu_service", "scripts")
PY_TEST_DIR = "tests"

# CLI entrypoints where stdout print() is part of the user interface.
PRINT_ALLOW_PREFIXES = (
    "backend/devtools/",
    "backend/migrate.py",
    "connector/",
    "scripts/",
)

_BLOCKING_ASYNC_CALLS = frozenset(
    {
        "time.sleep",
        "socket.getaddrinfo",
        "requests.get",
        "requests.post",
        "requests.put",
        "requests.delete",
        "requests.patch",
        "requests.head",
        "requests.request",
        "urllib.request.urlopen",
        "httpx.get",
        "httpx.post",
        "httpx.put",
        "httpx.delete",
        "httpx.patch",
        "httpx.head",
        "httpx.request",
        "subprocess.run",
        "subprocess.call",
        "subprocess.check_output",
        "subprocess.check_call",
    }
)

_UNSAFE_PY_CALLS = frozenset(
    {
        "eval",
        "exec",
        "pickle.loads",
        "pickle.load",
        "os.system",
        "os.popen",
    }
)

_META_COMMENT_RE = re.compile(
    r"(?:^\s*(?:#|//)\s*previously\b|"
    r"\bpreviously\s+(?:this|it|we|used|had|was|were|did|returned|called)\b|"
    r"\b(?:as requested|per user|fixed bug|was crashing|no longer needed)\b)",
    re.IGNORECASE,
)

# Decorative banners: repeated =/#/* runs or symbol-only divider lines (ignores `# --- heading`).
_BANNER_RUN_RE = re.compile(r"[=#*]{10,}")
_SYMBOL_ONLY_COMMENT_RE = re.compile(r"^#\s*[-=~#*+_]{15,}\s*$")


@dataclass(frozen=True)
class Finding:
    severity: str  # "hard" | "advisory"
    rule_id: str
    path: str
    line: int
    message: str


@dataclass(frozen=True)
class _PyContext:
    rel: str
    parent: dict[ast.AST, ast.AST]
    has_main_guard: bool


def _iter_files(rel_dirs: tuple[str, ...], suffixes: tuple[str, ...]) -> list[Path]:
    out: list[Path] = []
    for rel in rel_dirs:
        base = ROOT / rel
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix not in suffixes:
                continue
            parts = set(path.parts)
            if "__pycache__" in parts or "node_modules" in parts or "dist" in parts:
                continue
            out.append(path)
    return out


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return ""


def _build_parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    parent: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parent[child] = node
    return parent


def _is_protocol_or_abc(node: ast.ClassDef) -> bool:
    return any(_dotted_name(b).endswith(("Protocol", "ABC", "ABCMeta")) for b in node.bases)


def _is_empty_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and node.value in (None, "", 0, False):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)) and not node.elts:
        return True
    return isinstance(node, ast.Dict) and not node.keys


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
    return max(eq_targets.values(), default=0), max(isinstance_targets.values(), default=0)


def _max_nesting(node: ast.AST, depth: int = 0) -> int:
    best = depth
    elif_child = (
        node.orelse[0]
        if isinstance(node, ast.If) and len(node.orelse) == 1 and isinstance(node.orelse[0], ast.If)
        else None
    )
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        is_block = isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.Try))
        inc = 0 if child is elif_child else int(is_block)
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


def _in_abstract_class(ctx: _PyContext, node: ast.AST) -> bool:
    cur = ctx.parent.get(node)
    while cur is not None:
        if isinstance(cur, ast.ClassDef) and _is_protocol_or_abc(cur):
            return True
        cur = ctx.parent.get(cur)
    return False


def _in_async_fn(ctx: _PyContext, node: ast.AST) -> bool:
    cur = ctx.parent.get(node)
    while cur is not None:
        if isinstance(cur, ast.AsyncFunctionDef):
            return True
        if isinstance(cur, ast.FunctionDef):
            return False
        cur = ctx.parent.get(cur)
    return False


def _in_cli_main(ctx: _PyContext, node: ast.AST) -> bool:
    if not ctx.has_main_guard:
        return False
    cur = ctx.parent.get(node)
    while cur is not None:
        if isinstance(cur, ast.FunctionDef) and cur.name == "main":
            return True
        cur = ctx.parent.get(cur)
    return False


# ------------------------------------------------------------ Python app checks


def _scan_py_lines(rel: str, lines: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    if len(lines) > 800:
        findings.append(
            Finding("advisory", "SLOP-034", rel, 1, f"Large module ({len(lines)} lines > 800)")
        )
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
        if stripped.startswith("#") and _META_COMMENT_RE.search(stripped):
            findings.append(
                Finding("hard", "SLOP-069", rel, lineno, f"Meta/changelog comment: {stripped[:80]}")
            )
        if stripped.startswith("#") and (
            _BANNER_RUN_RE.search(stripped) or _SYMBOL_ONLY_COMMENT_RE.match(stripped)
        ):
            findings.append(
                Finding("advisory", "SLOP-070", rel, lineno, "Decorative ASCII banner comment")
            )
    return findings


def _check_except_handler(ctx: _PyContext, node: ast.ExceptHandler) -> list[Finding]:
    if node.type is None:
        return [Finding("hard", "SLOP-001", ctx.rel, node.lineno, "Bare 'except:' clause")]
    if _is_rethrow_only(node.body):
        try_parent = ctx.parent.get(node)
        is_guard = (
            isinstance(try_parent, ast.Try)
            and node in try_parent.handlers
            and any(
                not _is_rethrow_only(h.body)
                for h in try_parent.handlers[try_parent.handlers.index(node) + 1 :]
            )
        )
        if is_guard:
            return []
        return [
            Finding(
                "hard",
                "SLOP-005",
                ctx.rel,
                node.lineno,
                "Redundant try/except handler that only rethrows",
            )
        ]
    if not _is_broad_exception_type(node.type):
        return []
    if _is_noop_body(node.body):
        return [
            Finding(
                "hard",
                "SLOP-002",
                ctx.rel,
                node.lineno,
                "Broad 'except Exception: pass' swallows all errors silently",
            )
        ]
    if (
        len(node.body) == 1
        and isinstance(node.body[0], ast.Return)
        and (node.body[0].value is None or _is_empty_literal(node.body[0].value))
    ):
        return [
            Finding(
                "advisory",
                "SLOP-003",
                ctx.rel,
                node.lineno,
                "Broad 'except Exception' returns empty/None fallback silently",
            )
        ]
    return []


def _nested_stmt_blocks(stmt: ast.stmt) -> list[list[ast.stmt]]:
    if isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
        return [stmt.body, stmt.orelse]
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        return [stmt.body]
    if isinstance(stmt, ast.Try):
        blocks = [stmt.body, stmt.orelse, stmt.finalbody]
        blocks.extend(handler.body for handler in stmt.handlers)
        return blocks
    if isinstance(stmt, ast.Match):
        return [case.body for case in stmt.cases]
    return []


def _check_unreachable(rel: str, stmts: list[ast.stmt], owner: str) -> list[Finding]:
    findings: list[Finding] = []
    for idx, stmt in enumerate(stmts):
        if idx < len(stmts) - 1 and isinstance(
            stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)
        ):
            findings.append(
                Finding(
                    "hard",
                    "SLOP-025",
                    rel,
                    stmts[idx + 1].lineno,
                    f"Unreachable statement in '{owner}'",
                )
            )
            break
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for block in _nested_stmt_blocks(stmt):
            if block:
                findings.extend(_check_unreachable(rel, block, owner))
    return findings


def _check_function_def(
    ctx: _PyContext, node: ast.FunctionDef | ast.AsyncFunctionDef
) -> list[Finding]:
    findings: list[Finding] = []
    defaults = list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]
    for default in defaults:
        if isinstance(default, (ast.List, ast.Dict, ast.Set)):
            findings.append(
                Finding(
                    "hard",
                    "SLOP-045",
                    ctx.rel,
                    node.lineno,
                    f"Mutable default argument in '{node.name}'",
                )
            )

    if not _in_abstract_class(ctx, node):
        decs = {_dotted_name(d) for d in node.decorator_list}
        if "abstractmethod" not in decs and "abc.abstractmethod" not in decs:
            for stmt in node.body:
                if not (isinstance(stmt, ast.Raise) and isinstance(stmt.exc, (ast.Name, ast.Call))):
                    continue
                exc_name = _dotted_name(
                    stmt.exc.func if isinstance(stmt.exc, ast.Call) else stmt.exc
                )
                if exc_name == "NotImplementedError":
                    findings.append(
                        Finding(
                            "advisory",
                            "SLOP-027",
                            ctx.rel,
                            stmt.lineno,
                            f"NotImplementedError in '{node.name}'",
                        )
                    )

    span = (node.end_lineno or node.lineno) - node.lineno + 1
    if span > 120:
        findings.append(
            Finding(
                "advisory",
                "SLOP-034",
                ctx.rel,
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
                ctx.rel,
                node.lineno,
                f"Deep nesting ({nest} levels) in '{node.name}'",
            )
        )
    findings.extend(_check_unreachable(ctx.rel, node.body, node.name))
    return findings


def _check_if_node(ctx: _PyContext, node: ast.If) -> list[Finding]:
    findings: list[Finding] = []
    if isinstance(node.test, ast.Constant):
        findings.append(
            Finding(
                "hard",
                "SLOP-025",
                ctx.rel,
                node.lineno,
                f"Constant condition 'if {node.test.value!r}:'",
            )
        )
    parent = ctx.parent.get(node)
    if isinstance(parent, ast.If) and len(parent.orelse) == 1 and parent.orelse[0] is node:
        return findings
    eq_n, is_n = _if_chain_length(node)
    if eq_n >= 5:
        findings.append(
            Finding(
                "advisory",
                "SLOP-036",
                ctx.rel,
                node.lineno,
                f"Repetitive if/elif equality dispatch ladder ({eq_n} branches)",
            )
        )
    if is_n >= 5:
        findings.append(
            Finding(
                "advisory",
                "SLOP-037",
                ctx.rel,
                node.lineno,
                f"Repetitive isinstance() dispatch ladder ({is_n} branches)",
            )
        )
    return findings


def _check_call_node(ctx: _PyContext, node: ast.Call) -> list[Finding]:
    findings: list[Finding] = []
    fn_name = _dotted_name(node.func)
    if (
        fn_name == "print"
        and not ctx.rel.startswith(PRINT_ALLOW_PREFIXES)
        and not _in_cli_main(ctx, node)
    ):
        findings.append(
            Finding(
                "hard",
                "SLOP-026",
                ctx.rel,
                node.lineno,
                "Leftover print() in non-CLI module; use structured logging or remove",
            )
        )
    if _is_chained_dict_get(node):
        findings.append(
            Finding(
                "hard",
                "SLOP-047",
                ctx.rel,
                node.lineno,
                "Chained dict.get(..., {}).get(...) hides schema gaps",
            )
        )
    if _in_async_fn(ctx, node) and fn_name in _BLOCKING_ASYNC_CALLS:
        findings.append(
            Finding(
                "hard",
                "SLOP-048",
                ctx.rel,
                node.lineno,
                f"Blocking call '{fn_name}' directly inside async def",
            )
        )
    if fn_name in ("datetime.utcnow", "datetime.today") or (
        fn_name == "datetime.now" and not node.args and not node.keywords
    ):
        findings.append(
            Finding(
                "hard",
                "SLOP-052",
                ctx.rel,
                node.lineno,
                f"Naive datetime call '{fn_name}()'; use timezone-aware utcnow()",
            )
        )
    if fn_name in _UNSAFE_PY_CALLS:
        findings.append(
            Finding(
                "hard",
                "SLOP-075",
                ctx.rel,
                node.lineno,
                f"Unsafe dynamic execution/deserialization call '{fn_name}'",
            )
        )
    return findings


def _is_range_len_for(node: ast.For) -> bool:
    return (
        isinstance(node.iter, ast.Call)
        and _dotted_name(node.iter.func) == "range"
        and len(node.iter.args) == 1
        and isinstance(node.iter.args[0], ast.Call)
        and _dotted_name(node.iter.args[0].func) == "len"
    )


def scan_python_source(rel: str, text: str) -> list[Finding]:
    lines = text.splitlines()
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as exc:
        return [Finding("hard", "SLOP-SYNTAX", rel, exc.lineno or 1, f"Syntax error: {exc}")]

    findings = _scan_py_lines(rel, lines)
    has_main_guard = any(
        isinstance(stmt, ast.If)
        and isinstance(stmt.test, ast.Compare)
        and isinstance(stmt.test.left, ast.Name)
        and stmt.test.left.id == "__name__"
        for stmt in tree.body
    )
    ctx = _PyContext(rel=rel, parent=_build_parent_map(tree), has_main_guard=has_main_guard)

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            findings.extend(_check_except_handler(ctx, node))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            findings.extend(_check_function_def(ctx, node))
        elif isinstance(node, ast.For) and _is_range_len_for(node):
            findings.append(
                Finding(
                    "hard",
                    "SLOP-046",
                    rel,
                    node.lineno,
                    "C-style 'for i in range(len(...))' loop; use direct iteration or enumerate()",
                )
            )
        elif isinstance(node, ast.If):
            findings.extend(_check_if_node(ctx, node))
        elif isinstance(node, ast.Call):
            findings.extend(_check_call_node(ctx, node))
    return findings


def _scan_python_app(path: Path) -> list[Finding]:
    return scan_python_source(_rel(path), path.read_text(encoding="utf-8"))


# ----------------------------------------------------------- Python test checks


def scan_python_test_source(rel: str, text: str) -> list[Finding]:
    return _scan_python_test_source_impl(
        rel,
        text,
        dotted_name=_dotted_name,
        make_finding=Finding,
    )


def _scan_python_tests(path: Path) -> list[Finding]:
    return scan_python_test_source(_rel(path), path.read_text(encoding="utf-8"))


# -------------------------------------------------------------- Frontend checks


def scan_ts_source(
    rel: str,
    text: str,
    *,
    defined_vars: set[str] | None = None,
    is_test: bool = False,
) -> list[Finding]:
    return _scan_ts_source_impl(
        rel,
        text,
        meta_comment_re=_META_COMMENT_RE,
        make_finding=Finding,
        defined_vars=defined_vars,
        is_test=is_test,
    )


def _scan_frontend() -> list[Finding]:
    defined_vars, findings = scan_css_files(_iter_files, _rel, Finding)
    for path in _iter_files((FRONTEND_SRC.as_posix(),), (".ts", ".tsx")):
        rel = _rel(path)
        if rel == "frontend/src/api/schema.ts":
            continue
        is_test = ".test." in path.name or "/test/" in rel
        findings.extend(
            scan_ts_source(
                rel,
                path.read_text(encoding="utf-8"),
                defined_vars=defined_vars,
                is_test=is_test,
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


__all__ = [
    "FETCH_ALLOWLIST",
    "FRONTEND_SRC",
    "Finding",
    "PY_APP_DIRS",
    "PY_TEST_DIR",
    "ROOT",
    "main",
    "scan_python_source",
    "scan_python_test_source",
    "scan_repository",
    "scan_ts_source",
]


if __name__ == "__main__":
    raise SystemExit(main())
