"""HTTP contract tests for Continuous Manuscript Reader & 5 export formats (ADR-031, WRT-006)."""

from __future__ import annotations

import io
import zipfile

import pytest
from docx import Document

from tests.contract.test_canon_entities import _project_id, _publish_schema

pytestmark = pytest.mark.contract


def _seed_manuscript(auth_client, fake_container):
    project_id = _project_id(fake_container)
    _publish_schema(auth_client, project_id)
    base = f"/api/v1/projects/{project_id}"

    mara = auth_client.post(
        f"{base}/entities",
        json={"type": "Character", "name": "Mara Voss", "expected_revision": 0},
    ).json()
    arc = auth_client.post(
        f"{base}/plan",
        json={"kind": "arc", "title": "Act I: Fog", "expected_revision": 1},
    ).json()
    beat = auth_client.post(
        f"{base}/plan",
        json={
            "kind": "beat",
            "parent_id": arc["id"],
            "title": "Harbor Arrival",
            "expected_revision": 2,
        },
    ).json()
    s1 = auth_client.post(
        f"{base}/plan",
        json={
            "kind": "scene",
            "parent_id": beat["id"],
            "title": "Lantern Quay",
            "refs": [{"entity_id": mara["id"], "role": "point_of_view"}],
            "expected_revision": 3,
        },
    ).json()
    s2 = auth_client.post(
        f"{base}/plan",
        json={
            "kind": "scene",
            "parent_id": beat["id"],
            "title": "Salt Cellar",
            "expected_revision": 4,
        },
    ).json()
    s1_save = auth_client.put(
        f"{base}/plan/{s1['id']}/studio/text",
        json={"content": '@"Mara Voss" stepped onto the quay [TK: tide check].'},
    )
    assert s1_save.status_code == 200
    assert (
        auth_client.put(
            f"{base}/plan/{s2['id']}/studio/text",
            json={"content": "The iron latch groaned in the salt cellar."},
        ).status_code
        == 200
    )
    return base, s1, s2, s1_save.json()["version_id"]


def test_manuscript_read_and_all_five_export_formats_plus_branch_isolation(
    auth_client, fake_container
) -> None:
    base, s1, _, s1_version_id = _seed_manuscript(auth_client, fake_container)

    # GET /manuscript returns compiled chapters, word counts, and live [TK] count
    res = auth_client.get(f"{base}/manuscript")
    assert res.status_code == 200, res.text
    ms = res.json()
    assert ms["written_scenes"] == 2
    assert ms["tk_count"] == 1
    assert len(ms["chapters"]) == 1
    assert ms["chapters"][0]["title"] == "Harbor Arrival"
    assert "@" not in ms["chapters"][0]["scenes"][0]["plain_prose"]

    # Pre-flight refuse_if_present returns 400 when [TK] remains
    refused = auth_client.post(
        f"{base}/manuscript/export",
        json={"format": "markdown", "tk_mode": "refuse_if_present"},
    )
    assert refused.status_code == 400, refused.text

    # Export all 5 formats with tk_mode='strip'
    for fmt, ext in (
        ("markdown", ".md"),
        ("docx", ".docx"),
        ("docx_manuscript", "-manuscript.docx"),
        ("epub", ".epub"),
        ("latex", ".tex"),
    ):
        exp = auth_client.post(
            f"{base}/manuscript/export",
            json={
                "format": fmt,
                "tk_mode": "strip",
                "title": "Saltmere Chronicles",
                "author_name": "Jane Doe",
            },
        )
        assert exp.status_code == 200, f"{fmt}: {exp.text}"
        disp = exp.headers.get("content-disposition", "")
        assert ext in disp
        if fmt == "markdown":
            text = exp.content.decode("utf-8")
            assert "# Saltmere Chronicles" in text and "[TK" not in text
        elif fmt in ("docx", "docx_manuscript"):
            doc = Document(io.BytesIO(exp.content))
            assert any("Mara Voss" in p.text for p in doc.paragraphs)
        elif fmt == "epub":
            with zipfile.ZipFile(io.BytesIO(exp.content)) as zf:
                assert zf.namelist()[0] == "mimetype"
                assert "OEBPS/content.opf" in zf.namelist()
        elif fmt == "latex":
            tex = exp.content.decode("utf-8")
            assert r"\begin{document}" in tex and "Mara Voss" in tex

    # What-If branch isolation: editing Scene 1 in a what-if only affects that branch's manuscript
    what_if = auth_client.post(f"{base}/what-ifs", json={"name": "Dry Harbor"}).json()
    headers = {"X-Story-Branch": what_if["id"]}
    assert (
        auth_client.put(
            f"{base}/plan/{s1['id']}/studio/text",
            json={"content": "ALT_BRANCH_ONLY_LINE on the quay.", "base_version_id": s1_version_id},
            headers=headers,
        ).status_code
        == 200
    )
    main_ms = auth_client.get(f"{base}/manuscript").json()
    alt_ms = auth_client.get(f"{base}/manuscript", headers=headers).json()
    assert "ALT_BRANCH_ONLY_LINE" not in main_ms["chapters"][0]["scenes"][0]["plain_prose"]
    assert "ALT_BRANCH_ONLY_LINE" in alt_ms["chapters"][0]["scenes"][0]["plain_prose"]
