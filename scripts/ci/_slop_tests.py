"""Python test-suite slop checks for scripts.ci.slop_scan."""

from __future__ import annotations

import ast
from collections.abc import Callable
from typing import Protocol


class _FindingCtor(Protocol):
    def __call__(
        self, severity: str, rule_id: str, path: str, line: int, message: str
    ) -> object: ...


def _tautological_assert_reason(test: ast.expr) -> str | None:
    if isinstance(test, ast.Constant) and test.value is True:
        return "Tautological 'assert True'"
    if (
        isinstance(test, ast.UnaryOp)
        and isinstance(test.op, ast.Not)
        and isinstance(test.operand, ast.Constant)
        and test.operand.value is False
    ):
        return "Tautological 'assert not False'"
    if (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], (ast.Eq, ast.Is))
        and len(test.comparators) == 1
    ):
        left, right = test.left, test.comparators[0]
        if isinstance(left, ast.Name) and isinstance(right, ast.Name) and left.id == right.id:
            return "Self-comparison assertion"
        if (
            isinstance(left, ast.Constant)
            and isinstance(right, ast.Constant)
            and left.value == right.value
            and type(left.value) is type(right.value)
        ):
            return "Tautological constant equality assertion"
    return None


def _is_direct_assertion_call(cname: str) -> bool:
    leaf = cname.rsplit(".", 1)[-1]
    if cname in ("pytest.raises", "pytest.warns", "pytest.fail"):
        return True
    if leaf in ("raises", "warns", "fail"):
        return True
    return leaf.startswith("assert") or leaf.endswith("_assert")


def _helper_assertion_summary(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    known_names: set[str],
    dotted_name: Callable[[ast.AST], str],
) -> tuple[bool, set[str]]:
    has_direct = False
    callees: set[str] = set()
    for sub in ast.walk(fn):
        if isinstance(sub, ast.Assert):
            has_direct = True
            continue
        if not isinstance(sub, ast.Call):
            continue
        cname = dotted_name(sub.func)
        if _is_direct_assertion_call(cname):
            has_direct = True
        elif cname in known_names:
            callees.add(cname)
    return has_direct, callees


def _helpers_with_assertions(tree: ast.Module, dotted_name: Callable[[ast.AST], str]) -> set[str]:
    """Return names of module-level helper functions that contain assertions (transitively)."""
    defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    known = set(defs)
    valid: set[str] = set()
    edges: dict[str, set[str]] = {}
    for name, fn in defs.items():
        has_direct, callees = _helper_assertion_summary(fn, known, dotted_name)
        if has_direct:
            valid.add(name)
        if callees:
            edges[name] = callees

    changed = True
    while changed:
        changed = False
        for name, callees in edges.items():
            if name not in valid and (callees & valid):
                valid.add(name)
                changed = True
    return valid


def _scan_test_function(
    rel: str,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    asserting_helpers: set[str],
    dotted_name: Callable[[ast.AST], str],
    make_finding: _FindingCtor,
) -> list:
    findings: list = []
    for dec in node.decorator_list:
        dec_name = dotted_name(dec.func if isinstance(dec, ast.Call) else dec)
        if dec_name in ("pytest.mark.skip", "mark.skip", "unittest.skip"):
            findings.append(
                make_finding(
                    "advisory",
                    "SLOP-084",
                    rel,
                    dec.lineno,
                    f"Unconditionally skipped test '{node.name}'",
                )
            )

    has_check = False
    for sub in ast.walk(node):
        if isinstance(sub, ast.Assert):
            has_check = True
            reason = _tautological_assert_reason(sub.test)
            if reason:
                findings.append(
                    make_finding("hard", "SLOP-080", rel, sub.lineno, f"{reason} in '{node.name}'")
                )
        elif isinstance(sub, ast.Call):
            cname = dotted_name(sub.func)
            if cname == "time.sleep":
                findings.append(
                    make_finding(
                        "hard",
                        "SLOP-083",
                        rel,
                        sub.lineno,
                        f"time.sleep() inside test '{node.name}'; use condition wait or fake clock",
                    )
                )
            if _is_direct_assertion_call(cname) or cname in asserting_helpers:
                has_check = True

    if not has_check:
        findings.append(
            make_finding(
                "hard",
                "SLOP-081",
                rel,
                node.lineno,
                f"Test '{node.name}' has no assertion or exception expectation",
            )
        )
    return findings


def scan_python_test_source(
    rel: str,
    text: str,
    *,
    dotted_name: Callable[[ast.AST], str],
    make_finding: _FindingCtor,
) -> list:
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError:
        return []
    asserting_helpers = _helpers_with_assertions(tree, dotted_name)
    findings: list = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            findings.extend(
                _scan_test_function(rel, node, asserting_helpers, dotted_name, make_finding)
            )
    return findings
