"""Zero-token book pacing and reverse-outline analysis (ADR-031, WRT-004).

Aggregates reading-order scenes into deterministic metrics:
- Scene, beat, and arc word counts and share of manuscript
- POV distribution and gap warnings (4+ consecutive scenes without a recurring POV)
- Dialogue share, average sentence length, and coarse pace tag
- Goal/Conflict/Outcome (SceneIntent) sequences and consecutive quiet/action streaks
- Side-by-side Planned Summary vs. Written Summary (Reverse Outline)
- Live [TK], open comment, and open continuity check counts
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from backend.domain.scene_intent import Outcome, SceneIntent
from backend.domain.tk_markers import scan_tk_markers
from backend.domain.voice import measure

PaceTag = Literal["unwritten", "action", "dialogue", "reflective", "balanced"]
AlertSeverity = Literal["info", "warn"]

POV_GAP_THRESHOLD = 4
STREAK_THRESHOLD = 3


@dataclass(frozen=True)
class PacingSceneInput:
    """Pre-resolved reading-order scene data passed into the pure pacing analyzer."""

    plan_id: str
    title: str
    arc_id: str | None = None
    arc_title: str | None = None
    beat_id: str | None = None
    beat_title: str | None = None
    pov_entity_id: str | None = None
    pov_name: str | None = None
    planned_summary: str = ""
    intent: SceneIntent | None = None
    written_text: str = ""
    written_summary: str = ""
    open_comments: int = 0
    open_checks: int = 0


@dataclass(frozen=True)
class ScenePacingRow:
    plan_id: str
    scene_number: int
    title: str
    arc_id: str | None
    arc_title: str | None
    beat_id: str | None
    beat_title: str | None
    pov_entity_id: str | None
    pov_name: str | None
    written: bool
    words: int
    dialogue_share: float
    sentence_mean: float
    pace_tag: PaceTag
    outcome: Outcome | None
    planned_goal: str
    planned_obstacle: str
    planned_summary: str
    written_summary: str
    tk_count: int
    open_comments: int
    open_checks: int


@dataclass(frozen=True)
class PovBalanceRow:
    entity_id: str | None
    name: str
    scene_count: int
    written_scene_count: int
    word_count: int
    word_share: float
    max_gap_scenes: int
    longest_gap_after_scene: int | None
    gap_warning: bool


@dataclass(frozen=True)
class PartPacingRow:
    plan_id: str
    kind: Literal["arc", "beat"]
    title: str
    scene_count: int
    written_scenes: int
    words: int
    word_share: float


@dataclass(frozen=True)
class PacingAlert:
    kind: Literal[
        "pov_gap",
        "quiet_streak",
        "action_streak",
        "flat_outcomes",
        "unwritten_scenes",
    ]
    severity: AlertSeverity
    message: str
    scene_numbers: tuple[int, ...] = ()


@dataclass(frozen=True)
class BookPacingReport:
    total_scenes: int
    written_scenes: int
    total_words: int
    avg_scene_words: int
    overall_dialogue_share: float
    total_tk_markers: int
    pov_balance: tuple[PovBalanceRow, ...] = field(default_factory=tuple)
    arcs: tuple[PartPacingRow, ...] = field(default_factory=tuple)
    beats: tuple[PartPacingRow, ...] = field(default_factory=tuple)
    alerts: tuple[PacingAlert, ...] = field(default_factory=tuple)
    scenes: tuple[ScenePacingRow, ...] = field(default_factory=tuple)


def _classify_pace(written: bool, dialogue_share: float, sentence_mean: float) -> PaceTag:
    if not written:
        return "unwritten"
    if dialogue_share >= 0.48:
        return "dialogue"
    if sentence_mean > 0 and sentence_mean <= 13.5:
        return "action"
    if sentence_mean >= 20.5 and dialogue_share < 0.25:
        return "reflective"
    return "balanced"


def _excerpt_summary(text: str) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= 220:
        return cleaned
    return cleaned[:217].rstrip() + "…"


def analyze_book_pacing(scenes: Sequence[PacingSceneInput]) -> BookPacingReport:
    """Compute zero-token book pacing, POV gaps, streaks, and reverse outline."""
    rows: list[ScenePacingRow] = []
    total_words = 0
    weighted_dialogue = 0.0
    total_tk = 0

    for idx, item in enumerate(scenes, start=1):
        text = item.written_text.strip()
        if text:
            stats = measure(text)
            words = stats.words
            written = words > 0
            dialogue_share = round(float(stats.dialogue_share), 3) if written else 0.0
            sentence_mean = round(float(stats.sentence_mean), 1) if written else 0.0
            tk_count = len(scan_tk_markers(text))
        else:
            written = False
            words = 0
            dialogue_share = 0.0
            sentence_mean = 0.0
            tk_count = 0

        total_words += words
        weighted_dialogue += dialogue_share * words
        total_tk += tk_count

        written_summary = item.written_summary.strip() or (
            _excerpt_summary(text) if written else ""
        )
        pace_tag = _classify_pace(written, dialogue_share, sentence_mean)
        rows.append(
            ScenePacingRow(
                plan_id=item.plan_id,
                scene_number=idx,
                title=item.title,
                arc_id=item.arc_id,
                arc_title=item.arc_title,
                beat_id=item.beat_id,
                beat_title=item.beat_title,
                pov_entity_id=item.pov_entity_id,
                pov_name=item.pov_name,
                written=written,
                words=words,
                dialogue_share=dialogue_share,
                sentence_mean=sentence_mean,
                pace_tag=pace_tag,
                outcome=item.intent.outcome if item.intent else None,
                planned_goal=item.intent.goal if item.intent else "",
                planned_obstacle=item.intent.obstacle if item.intent else "",
                planned_summary=item.planned_summary.strip(),
                written_summary=written_summary,
                tk_count=tk_count,
                open_comments=item.open_comments,
                open_checks=item.open_checks,
            )
        )

    written_count = sum(1 for r in rows if r.written)
    avg_scene_words = round(total_words / written_count) if written_count else 0
    overall_dialogue = round(weighted_dialogue / total_words, 3) if total_words else 0.0

    # POV balance & gap analysis
    pov_positions: dict[str | None, list[int]] = {}
    pov_names: dict[str | None, str] = {}
    pov_words: dict[str | None, int] = {}
    pov_written: dict[str | None, int] = {}
    for row in rows:
        key = row.pov_entity_id
        pov_positions.setdefault(key, []).append(row.scene_number)
        pov_names[key] = row.pov_name or ("Unassigned POV" if key is None else key)
        pov_words[key] = pov_words.get(key, 0) + row.words
        pov_written[key] = pov_written.get(key, 0) + (1 if row.written else 0)

    pov_rows: list[PovBalanceRow] = []
    alerts: list[PacingAlert] = []
    for key, positions in pov_positions.items():
        max_gap = 0
        gap_after: int | None = None
        for a, b in zip(positions, positions[1:], strict=False):
            gap = b - a - 1
            if gap > max_gap:
                max_gap = gap
                gap_after = a
        gap_warning = key is not None and len(positions) >= 2 and max_gap >= POV_GAP_THRESHOLD
        words_for_pov = pov_words[key]
        share = round(words_for_pov / total_words, 3) if total_words else 0.0
        pov_rows.append(
            PovBalanceRow(
                entity_id=key,
                name=pov_names[key],
                scene_count=len(positions),
                written_scene_count=pov_written[key],
                word_count=words_for_pov,
                word_share=share,
                max_gap_scenes=max_gap,
                longest_gap_after_scene=gap_after,
                gap_warning=gap_warning,
            )
        )
        if gap_warning and gap_after is not None:
            alerts.append(
                PacingAlert(
                    kind="pov_gap",
                    severity="warn",
                    message=(
                        f"{pov_names[key]} disappears for {max_gap} consecutive scenes "
                        f"after Scene {gap_after}."
                    ),
                    scene_numbers=tuple(range(gap_after + 1, gap_after + max_gap + 1)),
                )
            )

    pov_rows.sort(key=lambda p: (-p.scene_count, -p.word_count, p.name.lower()))

    # Streak detection (reflective/quiet streaks, action streaks, flat yes/no outcomes)
    def _collect_streaks(
        predicate_tag: Literal["reflective", "action"],
        alert_kind: Literal["quiet_streak", "action_streak"],
        label: str,
    ) -> None:
        run: list[int] = []
        for r in rows:
            if r.pace_tag == predicate_tag:
                run.append(r.scene_number)
            else:
                if len(run) >= STREAK_THRESHOLD:
                    alerts.append(
                        PacingAlert(
                            kind=alert_kind,
                            severity="info",
                            message=(
                                f"{len(run)} consecutive {label} scenes "
                                f"(Scenes {run[0]}–{run[-1]})."
                            ),
                            scene_numbers=tuple(run),
                        )
                    )
                run = []
        if len(run) >= STREAK_THRESHOLD:
            alerts.append(
                PacingAlert(
                    kind=alert_kind,
                    severity="info",
                    message=(f"{len(run)} consecutive {label} scenes (Scenes {run[0]}–{run[-1]})."),
                    scene_numbers=tuple(run),
                )
            )

    _collect_streaks("reflective", "quiet_streak", "reflective/low-dialogue")
    _collect_streaks("action", "action_streak", "high-tempo/short-sentence")

    # Consecutive flat "yes" or "no" outcomes (without complication)
    flat_run: list[int] = []
    for r in rows:
        if r.outcome in ("yes", "no"):
            flat_run.append(r.scene_number)
        else:
            if len(flat_run) >= STREAK_THRESHOLD:
                alerts.append(
                    PacingAlert(
                        kind="flat_outcomes",
                        severity="info",
                        message=(
                            f"{len(flat_run)} scenes in a row resolve cleanly (plain yes/no "
                            f"without complication: Scenes {flat_run[0]}–{flat_run[-1]})."
                        ),
                        scene_numbers=tuple(flat_run),
                    )
                )
            flat_run = []
    if len(flat_run) >= STREAK_THRESHOLD:
        alerts.append(
            PacingAlert(
                kind="flat_outcomes",
                severity="info",
                message=(
                    f"{len(flat_run)} scenes in a row resolve cleanly (plain yes/no "
                    f"without complication: Scenes {flat_run[0]}–{flat_run[-1]})."
                ),
                scene_numbers=tuple(flat_run),
            )
        )

    # Arc and Beat rollups
    arc_acc: dict[str, list[ScenePacingRow]] = {}
    arc_titles: dict[str, str] = {}
    beat_acc: dict[str, list[ScenePacingRow]] = {}
    beat_titles: dict[str, str] = {}
    for r in rows:
        if r.arc_id:
            arc_acc.setdefault(r.arc_id, []).append(r)
            arc_titles[r.arc_id] = r.arc_title or r.arc_id
        if r.beat_id:
            beat_acc.setdefault(r.beat_id, []).append(r)
            beat_titles[r.beat_id] = r.beat_title or r.beat_id

    arcs = tuple(
        PartPacingRow(
            plan_id=aid,
            kind="arc",
            title=arc_titles[aid],
            scene_count=len(group),
            written_scenes=sum(1 for g in group if g.written),
            words=sum(g.words for g in group),
            word_share=round(sum(g.words for g in group) / total_words, 3) if total_words else 0.0,
        )
        for aid, group in arc_acc.items()
    )
    beats = tuple(
        PartPacingRow(
            plan_id=bid,
            kind="beat",
            title=beat_titles[bid],
            scene_count=len(group),
            written_scenes=sum(1 for g in group if g.written),
            words=sum(g.words for g in group),
            word_share=round(sum(g.words for g in group) / total_words, 3) if total_words else 0.0,
        )
        for bid, group in beat_acc.items()
    )

    return BookPacingReport(
        total_scenes=len(rows),
        written_scenes=written_count,
        total_words=total_words,
        avg_scene_words=avg_scene_words,
        overall_dialogue_share=overall_dialogue,
        total_tk_markers=total_tk,
        pov_balance=tuple(pov_rows),
        arcs=arcs,
        beats=beats,
        alerts=tuple(alerts),
        scenes=tuple(rows),
    )


__all__ = [
    "POV_GAP_THRESHOLD",
    "STREAK_THRESHOLD",
    "BookPacingReport",
    "PaceTag",
    "PacingAlert",
    "PacingSceneInput",
    "PartPacingRow",
    "PovBalanceRow",
    "ScenePacingRow",
    "analyze_book_pacing",
]
