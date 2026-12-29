# 12 — Test & Verification Slop

AI-generated tests routinely achieve high line coverage while providing almost zero regression safety (*SpecStory / ISTQB 2026*: 80.2% of agent test edits lacked strong independent oracle signals). A test that cannot fail when the production code breaks is worse than no test because it creates false confidence.

---

## SLOP-080 · Tautological Tests (Repeated Logic, Mocked Subject, Self-Comparison)

Computes the expected value using the same implementation function, constant, or mock as the actual result — so any bug in the implementation appears on both sides of `==` and the test stays green.

```python
# SLOP — tests the mock instead of the code under test
def test_calculate_pacing(monkeypatch):
    monkeypatch.setattr(service, "book_pacing", AsyncMock(return_value={"scenes": 3}))
    res = await service.book_pacing(scope, ws, prj)
    assert res["scenes"] == 3
```

```python
# SLOP — repeats the production formula so a threshold bug passes both sides
expected = 0 if subtotal >= FREE_MIN else 15
assert delivery_fee(subtotal) == expected
```

```python
# CLEAN — assert concrete domain behavior against an independent oracle
assert delivery_fee(200.00) == 0.00
assert delivery_fee(199.99) == 15.00
```

- **Why it slips through:** Looks like a thorough equality assertion and bumps line coverage.
- **Detection:** Trace every expected value back to its source; flag assertions comparing constants to constants (`assert True`), variables to themselves, or mocking the unit under test.
- **Remediation:** Test the real component against concrete expected outputs derived from requirements; fake only external I/O ports.

---

## SLOP-081 · Vacuous / Weak Assertions & Assertion-Free Tests

Runs code only to prove "it didn't crash" (`assert result is not None`, `assert isinstance(res, dict)`, `assert resp.status_code in (200, 400, 500)`, or zero `assert` statements), missing wrong data, dropped fields, and silent failures.

```python
# SLOP
def test_export_epub():
    data = export_epub(manuscript)
    assert data is not None
    assert len(data) > 0
```

```python
# CLEAN — inspect actual EPUB ZIP structure, mimetype, XML well-formedness, and stripped marks
def test_export_epub():
    data = export_epub(manuscript)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.read("mimetype") == b"application/epub+zip"
        xhtml = zf.read("OEBPS/chapter_1.xhtml").decode("utf-8")
        ET.fromstring(xhtml)  # proves valid XML 1.0
        assert "[[Ines]]" not in xhtml
        assert "Ines" in xhtml
```

- **Why it slips through:** Passes 100% of the time and executes every line in coverage reports.
- **Detection:** Python AST scan in `tests/` for test functions with zero `assert`/`pytest.raises` calls, or tests whose only assertions are `is not None` / `assert True` / `len(...) >= 0`.
- **Remediation:** Assert exact domain invariants, persisted state changes, and failure rejection behavior.

---

## SLOP-082 · Empty-Fixture / Happy-Path-Only Tests

Tests endpoints or MCP tools only against an empty story (`items: []`), so serialization loops (`for item in items: ... item.authority.value`) never execute even a single iteration and ship with guaranteed runtime `AttributeError` / `TypeError` crashes.

```python
# SLOP — empty project passes even when the loop body crashes on the first real record!
def test_list_what_ifs(auth_client, key):
    res = call_mcp(auth_client, key, "list_what_ifs")
    assert res["isError"] is False
    assert res["structuredContent"]["what_ifs"] == []
```

```python
# CLEAN — populate real records so every serialization field and filter executes
def test_list_what_ifs(auth_client, key):
    created = call_mcp(auth_client, key, "create_what_if", {"name": "Storm Night"})
    res = call_mcp(auth_client, key, "list_what_ifs")
    assert res["structuredContent"]["what_ifs"][0]["id"] == created["structuredContent"]["branch_id"]
```

- **Why it slips through:** Coverage marks the function "called" while leaving loop bodies at 0 executions.
- **Detection:** Audit contract tests for empty list assertions (`== []`) with no populated-fixture companion test.
- **Remediation:** Populate realistic non-empty fixtures (including edge cases like secrets, `[TK]` markers, unmet characters, What-If branches) in contract tests.

---

## SLOP-083 · Implementation-Coupled Mock Assertions & Brittle Plumbing Tests

Asserts exact internal call sequences (`mock_store.list_a.assert_called_once_with(...)`) instead of observable outcomes, breaking whenever internals are refactored (e.g., replacing N+1 calls with a batch loader) while catching zero behavior bugs.

```python
# SLOP — breaks when N+1 loop is optimized to a batch query, even though behavior improved
mock_sources.latest_version.assert_any_call(ws, prj, "src_1")
assert mock_sources.latest_version.call_count == 2
```

```python
# CLEAN — assert observable output via port fakes (tests/doubles.py)
report = await pacing_service.book_pacing(scope, ws, prj)
assert [s.words for s in report.scenes] == [420, 310]
```

- **Why it slips through:** Feels rigorous because assertions are strict, yet couples tests to private implementation details.
- **Detection:** Audit `assert_called_with` / `call_count` checks on internal helpers in `tests/`.
- **Remediation:** Use Novel Engine's in-memory port fakes (`tests/doubles.py`) and verify observable outputs and persisted state.

---

## SLOP-084 · Test Tampering, Skipped Assertions & Flaky Wall-Clock Sleeps

Weakens an existing failing test to make CI green (`@pytest.mark.skip`, loosening status-code checks, blindly re-recording snapshots without inspection), or uses `time.sleep(0.5)` / tight wall-clock thresholds that flake under parallel CI load.

```python
# SLOP
@pytest.mark.skip(reason="flaky")  # hides a real regression
def test_revocation_kills_session(): ...

time.sleep(1.0)  # slow and racy under load
```

```python
# CLEAN — drive deterministic fake clocks / job_runner.run_once() and fix root causes
await fake_container.job_runner.run_once()
assert fake_container.mcp_sessions.get(sid, key_id=key_id, workspace_id=ws) is None
```

- **Why it slips through:** Turns a failing pipeline green immediately.
- **Detection:** Audit `pytest.mark.skip`, `it.skip`/`test.skip`, `time.sleep` in tests, and PR diffs that weaken existing assertions.
- **Remediation:** Use deterministic fake clocks (`backend/ports.py` `Clock`), explicit `job_runner.run_once()`, and React Testing Library `findBy*`/`waitFor`; never silence a legitimate failing test.
