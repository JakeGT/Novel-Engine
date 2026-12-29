"""What a change to the story touches: the dependency index, read on demand (CON-007, CON-017).

Before a change is approved, the author sees what depends on what it changes. The
answer is worked out from data the story already keeps, the same way every time,
with no model:

- the plan: scenes and other parts whose people and places, conditions or reveals
  name a changed entry or fact, and threads that are about it or that a changed part
  of the plan opens, moves along or resolves;
- story rules that are about a changed entry, before or after the change;
- kept drafts whose recorded context included a changed entry, fact or part of the
  plan (the context manifest lists every record it gave);
- what characters believe and know: beliefs held by a changed entry or about it, and
  beliefs that match a changed fact (which is what the story counts as knowing it);
- events a changed entry takes part in or happens at, and changed or removed events;
- pictures linked to a changed entry (their accepted descriptions are compared with
  the words, CON-004);
- checks and notes in the scene studio that name a changed entry, from each scene's
  newest kept check and the assistant's notes on its saved words (CON-001);
- the author's writing, through the passage index, which keeps the entries each
  passage names (never the words).

Each dependent is classified. *Affected* means the story's own records name the
changed thing. *May be affected* means writing mentions it by name, which is
evidence, not proof. Everything the index does not cover is listed as *not checked*,
so an incomplete answer is never presented as the whole (plan/13, "Incremental
invalidation"). This is the same split a refactoring preview makes between code
references and matches in comments and text.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from backend.domain.canon.assertions import Belief
from backend.domain.canon.events import Event
from backend.domain.canon.phrasing import phrase
from backend.domain.canon.plans import PlanItem, PlanKind
from backend.domain.canon.propositions import entity_ref_id, object_value
from backend.domain.knowledge import scene_reveals
from backend.domain.operations import (
    AmendEventOp,
    AmendFactOp,
    AssertBeliefOp,
    AssertFactOp,
    CanonOperation,
    CloseBeliefOp,
    CloseFactOp,
    CreateEntityOp,
    CreateEventOp,
    CreatePlanItemOp,
    LinkAssetOp,
    MergeEntitiesOp,
    RestoreEntityOp,
    RetireEntityOp,
    RetireEventOp,
    RetirePlanItemOp,
    UpdateEntityOp,
    UpdatePlanItemOp,
)
from backend.domain.rules import (
    FactIndex,
    RuleStatus,
    StoryRule,
    World,
    WorldFact,
    referenced_ids,
    selected_entries,
)
from backend.domain.scene_conditions import condition_reading, scene_conditions
from backend.domain.threads import thread_advances
from backend.domain.validation import RuleEnforcement

Level = Literal["affected", "may_be_affected"]
Kind = Literal[
    "scene",
    "plan",
    "thread",
    "rule",
    "draft",
    "belief",
    "event",
    "picture",
    "finding",
    "scene_text",
    "text",
]

# Enough to act on; past this the answer says it stopped.
MAX_DEPENDENTS = 200

_ROLE = {
    "point_of_view": "{name} is the point of view",
    "place": "{name} is where it happens",
    "participant": "{name} is in it",
    "about": "It is about {name}",
}
_STEP = {"opens": "It opens", "advances": "It moves along", "resolves": "It resolves"}


@dataclass
class Touched:
    """What a change names: entries, facts and parts of the plan, each with how it changes."""

    entries: dict[str, str] = field(default_factory=dict)
    facts: dict[str, str] = field(default_factory=dict)
    plans: dict[str, str] = field(default_factory=dict)
    # Threads a new or changed part of the plan would open, move along or resolve, and why.
    threads: dict[str, list[str]] = field(default_factory=dict)
    # Events the change itself changes or removes, and how.
    events: dict[str, str] = field(default_factory=dict)
    # What the change does, in the author's words: "Mara is changed".
    about: list[str] = field(default_factory=list)
    # New entries are not in the index yet.
    new_entries: int = 0

    def entry(self, entry_id: str, name: str) -> None:
        self.entries.setdefault(entry_id, name)

    def say(self, words: str) -> None:
        if words not in self.about:
            self.about.append(words)

    @property
    def ids(self) -> set[str]:
        return set(self.entries) | set(self.facts) | set(self.plans) | set(self.events)


@dataclass(frozen=True)
class StoryFacts:
    """The story as the dependency index reads it: names and the ends of every fact."""

    names: Mapping[str, str]
    facts: Mapping[str, WorldFact]
    # belief id -> (holder, subject)
    beliefs: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    # event id -> the entries it involves
    events: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    plans: Mapping[str, PlanItem] = field(default_factory=dict)
    # The beliefs and events themselves, for what they say (CON-017).
    belief_records: Mapping[str, Belief] = field(default_factory=dict)
    event_records: Mapping[str, Event] = field(default_factory=dict)
    # Every name an entry goes by (its name and other names).
    names_of: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def name(self, entry_id: str) -> str:
        return self.names.get(entry_id, "an entry")

    def reading(self, fact: WorldFact) -> str:
        other = (
            self.name(fact.object_id) if fact.object_id is not None else (fact.value or "something")
        )
        return f"{self.name(fact.subject_id)} {phrase(fact.predicate)} {other}"

    def ends(self, fact_id: str) -> set[str]:
        fact = self.facts.get(fact_id)
        if fact is None:
            return set()
        return {fact.subject_id} | ({fact.object_id} if fact.object_id else set())


@dataclass
class Dependent:
    kind: Kind
    level: Level
    id: str
    title: str
    reasons: list[str] = field(default_factory=list)
    # Where to open it: a scene in the studio or plan, a text at a passage.
    plan_id: str | None = None
    source_id: str | None = None
    version_id: str | None = None
    start: int | None = None
    end: int | None = None
    # How many passages mention it, for writing.
    count: int = 0


@dataclass(frozen=True)
class Mention:
    """One passage the index says names an entry, in a text usable in this line of the story."""

    source_id: str
    title: str
    version_id: str
    start: int
    end: int
    entity_ids: tuple[str, ...]
    # The scene this text is the prose of, if it is one.
    plan_id: str | None = None


@dataclass(frozen=True)
class KeptDraft:
    """A kept version of a scene's prose and the records its context gave."""

    plan_id: str
    title: str
    version_id: str
    version_number: int
    records: frozenset[str]


@dataclass(frozen=True)
class AfterChange:
    """How something would read once the change is kept, worked out on a scratch copy of
    the story with the change applied (CON-017): a scene's condition, or what the
    reader's guide says the reader learns in a scene."""

    # condition (a scene's condition in the plan) or reader (the reader's guide)
    kind: Literal["condition", "reader"]
    plan_id: str
    # The scene's title, as it would be after the change.
    title: str
    # What changes, in a sentence, with how it reads now and how it would read.
    words: str
    now: str = ""
    after: str = ""


@dataclass
class Impact:
    about: list[str]
    affected: list[Dependent]
    may_be_affected: list[Dependent]
    not_checked: list[str]
    # How the plan's conditions and the reader's guide would read after the change, from
    # a scratch copy of the story; empty when nothing there would read differently.
    after_change: list[AfterChange] = field(default_factory=list)
    # Whether that copy was worked out (only for a proposed change).
    scratch: bool = False


# ---------------------------------------------------------------- what a change names


def touched_by(operations: Sequence[CanonOperation], story: StoryFacts) -> Touched:
    """Everything these changes name, read against the story as it stands."""
    touched = Touched()
    new_names: dict[str, str] = {}
    for operation in operations:
        if isinstance(operation, CreateEntityOp):
            new_names[operation.id] = operation.name
            touched.new_entries += 1
            touched.say(f"{operation.name} is added")

    def name(entry_id: str) -> str:
        return new_names.get(entry_id) or story.name(entry_id)

    def existing(entry_id: str) -> None:
        if entry_id in story.names:
            touched.entry(entry_id, story.name(entry_id))

    def _on_update_entity(op: UpdateEntityOp) -> None:
        existing(op.id)
        touched.say(f"{name(op.id)} is changed")

    def _on_retire_entity(op: RetireEntityOp) -> None:
        existing(op.id)
        touched.say(f"{name(op.id)} is archived")

    def _on_restore_entity(op: RestoreEntityOp) -> None:
        existing(op.id)
        touched.say(f"{name(op.id)} is brought back")

    def _on_merge_entities(op: MergeEntitiesOp) -> None:
        # Everything that names either entry depends on a merge.
        existing(op.id)
        existing(op.into)
        touched.say(f"{name(op.id)} is merged into {name(op.into)}")

    def _on_assert_fact(op: AssertFactOp) -> None:
        proposition = op.proposition
        other_id = entity_ref_id(proposition.object)
        for entry_id in (proposition.subject_id, other_id):
            if entry_id:
                existing(entry_id)
        value = object_value(proposition.object)
        other = name(other_id) if other_id else (str(value) if value is not None else "")
        words = f"{name(proposition.subject_id)} {phrase(proposition.predicate)} {other}"
        touched.say(f"New fact: {words.strip()}")

    def _on_change_fact(op: CloseFactOp | AmendFactOp) -> None:
        fact = story.facts.get(op.id)
        if fact is None:
            return
        reading = story.reading(fact)
        touched.facts[fact.id] = reading
        for entry_id in story.ends(fact.id):
            existing(entry_id)
        ended = isinstance(op, CloseFactOp)
        touched.say(
            f"No longer true: {reading}" if ended else f"When or who knows changes: {reading}"
        )

    def _on_assert_belief(op: AssertBeliefOp) -> None:
        for entry_id in (op.holder_entity_id, op.proposition.subject_id):
            existing(entry_id)
        touched.say(f"{name(op.holder_entity_id)} comes to believe something")

    def _on_close_belief(op: CloseBeliefOp) -> None:
        belief = story.beliefs.get(op.id)
        if belief is not None:
            for entry_id in belief:
                existing(entry_id)
            touched.say(f"{name(belief[0])} stops believing something")

    def _on_create_event(op: CreateEventOp) -> None:
        involved = [item.entity_id for item in op.participants]
        for entry_id in [*involved, *op.location_ids]:
            existing(entry_id)
        touched.say(f"New event: {op.name}")

    def _on_change_event(op: AmendEventOp | RetireEventOp) -> None:
        for entry_id in story.events.get(op.id, ()):
            existing(entry_id)
        amended = isinstance(op, AmendEventOp)
        touched.events[op.id] = (
            "The change moves or changes it" if amended else "The change removes it"
        )
        touched.say("An event changes" if amended else "An event is removed")

    def _on_link_asset(op: LinkAssetOp) -> None:
        if op.target_record_type == "entity":
            existing(op.target_id)
            touched.say(f"A picture is linked to {name(op.target_id)}")

    def _on_change_plan(op: UpdatePlanItemOp | RetirePlanItemOp) -> None:
        item = story.plans.get(op.id)
        if item is None:
            return
        touched.plans[item.id] = item.title
        touched.say(
            f"“{item.title}” in the plan is "
            + ("removed" if isinstance(op, RetirePlanItemOp) else "changed")
        )
        if isinstance(op, UpdatePlanItemOp):
            _threads_named(op, item.title, "changes", story, touched)

    def _on_create_plan(op: CreatePlanItemOp) -> None:
        touched.say(f"“{op.title}” is added to the plan")
        _threads_named(op, op.title, "is added", story, touched)

    handlers: dict[type[Any], Callable[[Any], None]] = {
        UpdateEntityOp: _on_update_entity,
        RetireEntityOp: _on_retire_entity,
        RestoreEntityOp: _on_restore_entity,
        MergeEntitiesOp: _on_merge_entities,
        AssertFactOp: _on_assert_fact,
        CloseFactOp: _on_change_fact,
        AmendFactOp: _on_change_fact,
        AssertBeliefOp: _on_assert_belief,
        CloseBeliefOp: _on_close_belief,
        CreateEventOp: _on_create_event,
        AmendEventOp: _on_change_event,
        RetireEventOp: _on_change_event,
        LinkAssetOp: _on_link_asset,
        UpdatePlanItemOp: _on_change_plan,
        RetirePlanItemOp: _on_change_plan,
        CreatePlanItemOp: _on_create_plan,
    }

    for operation in operations:
        handler = handlers.get(type(operation))
        if handler is not None:
            handler(operation)
    return touched


def _threads_named(
    operation: CreatePlanItemOp | UpdatePlanItemOp,
    title: str,
    how: str,
    story: StoryFacts,
    touched: Touched,
) -> None:
    """A thread a new or changed part of the plan would open, move along or resolve."""
    for step, ids in (
        ("opens", operation.sets_up or []),
        ("moves along", thread_advances(operation.details or {})),
        ("resolves", operation.pays_off or []),
    ):
        for thread_id in ids:
            thread = story.plans.get(thread_id)
            if thread is None or thread.kind is not PlanKind.THREAD:
                continue
            reasons = touched.threads.setdefault(thread.id, [])
            reason = f"“{title}”, which {how}, {step} it"
            if reason not in reasons:
                reasons.append(reason)


def touched_entry(entry_id: str, story: StoryFacts) -> Touched:
    """Everything that depends on one entry, as if it were about to change."""
    touched = Touched()
    touched.entry(entry_id, story.name(entry_id))
    touched.say(f"{story.name(entry_id)} is changed")
    return touched


# ----------------------------------------------------------------- what depends on it


def plan_dependents(touched: Touched, story: StoryFacts) -> list[Dependent]:
    """Scenes, other parts of the plan, and threads whose records name what changes."""
    found: list[Dependent] = []
    entries = touched.entries
    names = dict(story.names)
    for item in story.plans.values():
        if not item.is_active or item.id in touched.plans:
            continue  # inactive, or itself what changes
        reasons: list[str] = []
        for ref in item.refs:
            if ref.entity_id in entries:
                template = _ROLE.get(ref.role, "{name} is part of it")
                reasons.append(template.format(name=entries[ref.entity_id]))
        for condition in scene_conditions(item.details):
            others = {condition.entity_id} if condition.entity_id else set()
            if condition.check is not None and condition.check.pattern.other_id:
                others.add(condition.check.pattern.other_id)
            if others & set(entries):
                when = "before" if condition.when == "before" else "after"
                reading = condition_reading(condition, names)
                reasons.append(f"A condition {when} it: “{reading}”")
        for reveal in scene_reveals(item.details):
            direct = reveal.fact_id in touched.facts
            about = story.ends(reveal.fact_id) & set(entries)
            if not (direct or about):
                continue
            fact = story.facts.get(reveal.fact_id)
            reading = story.reading(fact) if fact is not None else "a fact"
            verb = "shows the reader" if reveal.how == "shown" else "hints to the reader"
            reasons.append(f"It {verb}: {reading}")
        advancing = thread_advances(item.details)
        for thread_id, title in touched.plans.items():
            if thread_id == item.id:
                continue
            for step, ids in (
                ("opens", item.sets_up),
                ("advances", advancing),
                ("resolves", item.pays_off),
            ):
                if thread_id in ids:
                    reasons.append(f"{_STEP[step]} “{title}”")
        if item.kind is PlanKind.THREAD:
            # A thread is also touched when a part of the plan that carries it changes.
            reasons.extend(touched.threads.get(item.id, []))
            for other_id, title in touched.plans.items():
                other = story.plans.get(other_id)
                if other is None:
                    continue
                steps = [
                    word
                    for word, ids in (
                        ("opens", other.sets_up),
                        ("moves along", thread_advances(other.details)),
                        ("resolves", other.pays_off),
                    )
                    if item.id in ids
                ]
                if steps:
                    reasons.append(f"“{title}”, which changes, {' and '.join(steps)} it")
        if not reasons:
            continue
        kind: Kind = (
            "scene"
            if item.kind is PlanKind.SCENE
            else "thread"
            if item.kind is PlanKind.THREAD
            else "plan"
        )
        found.append(
            Dependent(
                kind=kind,
                level="affected",
                id=item.id,
                title=item.title,
                reasons=_unique(reasons),
                plan_id=item.id,
            )
        )
    return found


def rule_dependents(
    touched: Touched, rules: Iterable[StoryRule], before: World, after: World
) -> list[Dependent]:
    """Story rules about a changed entry, before or after the change."""
    ids = set(touched.entries)
    if not ids:
        return []
    indexes = (FactIndex(before), FactIndex(after))
    found: list[Dependent] = []
    for rule in rules:
        reasons: list[str] = []
        about = {
            entry.id
            for world, index in zip((before, after), indexes, strict=True)
            for entry in selected_entries(rule.body, world, ids, index=index)
        }
        for entry_id in sorted(about, key=lambda value: touched.entries[value]):
            reasons.append(f"It applies to {touched.entries[entry_id]}")
        for entry_id in sorted(referenced_ids(rule.body) & ids - about):
            reasons.append(f"It names {touched.entries[entry_id]}")
        if not reasons:
            continue
        if rule.status is RuleStatus.PAUSED:
            reasons.append("It is paused, so it is not checked now")
        elif rule.enforcement is RuleEnforcement.BLOCKING:
            reasons.append("It stops a change that breaks it")
        found.append(
            Dependent(kind="rule", level="affected", id=rule.id, title=rule.title, reasons=reasons)
        )
    return found


def draft_dependents(
    touched: Touched, drafts: Iterable[KeptDraft], story: StoryFacts
) -> list[Dependent]:
    """Kept drafts whose context included what changes, one entry per scene."""
    by_scene: dict[str, Dependent] = {}
    for draft in sorted(drafts, key=lambda item: (item.plan_id, -item.version_number)):
        given: list[str] = []
        for record_id in sorted(draft.records):
            if record_id in touched.entries:
                given.append(touched.entries[record_id])
            elif record_id in touched.facts:
                given.append(touched.facts[record_id])
            elif record_id in touched.plans:
                given.append(f"“{touched.plans[record_id]}”")
            elif story.ends(record_id) & set(touched.entries):
                fact = story.facts[record_id]
                given.append(story.reading(fact))
        if not given:
            continue
        shown = ", ".join(_unique(given)[:3]) + (" and more" if len(_unique(given)) > 3 else "")
        reason = f"Version {draft.version_number} was drafted with {shown} in what was given"
        current = by_scene.get(draft.plan_id)
        if current is None:
            by_scene[draft.plan_id] = Dependent(
                kind="draft",
                level="affected",
                id=draft.plan_id,
                title=draft.title,
                reasons=[reason],
                plan_id=draft.plan_id,
                version_id=draft.version_id,
            )
        else:
            current.reasons.append(reason)
    return list(by_scene.values())


def own_text_dependents(
    touched: Touched, manuscripts: Mapping[str, tuple[str, str]]
) -> list[Dependent]:
    """The written text of a scene whose plan changes: written to the plan as it was.

    ``manuscripts`` is plan id -> (source id, the text's title) in this line of the story.
    """
    found: list[Dependent] = []
    for plan_id, title in touched.plans.items():
        if plan_id not in manuscripts:
            continue
        source_id, _ = manuscripts[plan_id]
        found.append(
            Dependent(
                kind="scene_text",
                level="may_be_affected",
                id=source_id,
                title=title,
                reasons=["It was written to the scene’s plan as it was before this change"],
                plan_id=plan_id,
                source_id=source_id,
            )
        )
    return found


def text_dependents(touched: Touched, mentions: Iterable[Mention]) -> list[Dependent]:
    """Writing whose passages name a changed entry. Named is not the same as depends on."""
    ids = set(touched.entries)
    found: dict[str, Dependent] = {}
    named: dict[str, list[str]] = {}
    for passage in mentions:
        shared = [entry_id for entry_id in passage.entity_ids if entry_id in ids]
        if not shared:
            continue
        current = found.get(passage.source_id)
        if current is None:
            current = found[passage.source_id] = Dependent(
                kind="scene_text" if passage.plan_id else "text",
                level="may_be_affected",
                id=passage.source_id,
                title=passage.title,
                plan_id=passage.plan_id,
                source_id=passage.source_id,
                version_id=passage.version_id,
                start=passage.start,
                end=passage.end,
            )
            named[passage.source_id] = []
        current.count += 1
        for entry_id in shared:
            if touched.entries[entry_id] not in named[passage.source_id]:
                named[passage.source_id].append(touched.entries[entry_id])
    for source_id, dependent in found.items():
        who = _and(named[source_id])
        where = "1 passage" if dependent.count == 1 else f"{dependent.count} passages"
        dependent.reasons = [f"Mentions {who} by name in {where}"]
    return list(found.values())


def _proposition_reading(proposition: object, story: StoryFacts) -> str:
    other_id = getattr(getattr(proposition, "object", None), "entity_id", None)
    value = getattr(getattr(proposition, "object", None), "value", None)
    other = story.name(other_id) if other_id else ("" if value is None else str(value))
    subject = story.name(str(getattr(proposition, "subject_id", "")))
    return f"{subject} {phrase(str(getattr(proposition, 'predicate', '')))} {other}".strip()


def _same_claim(belief: Belief, fact: WorldFact) -> bool:
    proposition = belief.proposition
    other = getattr(proposition.object, "entity_id", None)
    value = getattr(proposition.object, "value", None)
    return (
        proposition.subject_id == fact.subject_id
        and proposition.predicate == fact.predicate
        and (other == fact.object_id if fact.object_id is not None else value == fact.value)
    )


def belief_dependents(touched: Touched, story: StoryFacts) -> list[Dependent]:
    """What characters believe or know that a change touches, one row per character."""
    ids = set(touched.entries)
    facts = [story.facts[fact_id] for fact_id in touched.facts if fact_id in story.facts]
    by_holder: dict[str, Dependent] = {}
    for belief in story.belief_records.values():
        if belief.closed_revision is not None:
            continue
        reasons: list[str] = []
        reading = _proposition_reading(belief.proposition, story)
        about = {belief.proposition.subject_id} | (
            {getattr(belief.proposition.object, "entity_id", None)} - {None}
        )
        if any(_same_claim(belief, fact) for fact in facts):
            reasons.append(f"Knows what changes: {reading}")
        elif belief.holder_entity_id in ids:
            reasons.append(f"Believes: {reading}")
        elif about & ids:
            reasons.append(
                f"Believes something about {touched.entries[str(next(iter(about & ids)))]}: {reading}"
            )
        if not reasons:
            continue
        holder = belief.holder_entity_id
        current = by_holder.get(holder)
        if current is None:
            by_holder[holder] = Dependent(
                kind="belief",
                level="affected",
                id=holder,
                title=story.name(holder),
                reasons=reasons,
            )
        else:
            current.reasons = _unique([*current.reasons, *reasons])
    for dependent in by_holder.values():
        if len(dependent.reasons) > 4:
            more = len(dependent.reasons) - 3
            dependent.reasons = [*dependent.reasons[:3], f"and {more} more"]
    return list(by_holder.values())


def event_dependents(
    touched: Touched, story: StoryFacts, changed_events: Mapping[str, str] | None = None
) -> list[Dependent]:
    """Events a changed entry takes part in or happens at, and events the change itself
    changes or removes (``changed_events``: event id -> how)."""
    ids = set(touched.entries)
    found: list[Dependent] = []
    for event in story.event_records.values():
        if event.retired_revision is not None:
            continue
        reasons: list[str] = []
        how = (changed_events or {}).get(event.id)
        if how:
            reasons.append(how)
        for participant in event.participants:
            if participant.entity_id in ids:
                reasons.append(f"{touched.entries[participant.entity_id]} takes part in it")
        for place in event.location_ids:
            if place in ids:
                reasons.append(f"It happens at {touched.entries[place]}")
        if reasons:
            found.append(
                Dependent(
                    kind="event",
                    level="affected",
                    id=event.id,
                    title=event.name,
                    reasons=_unique(reasons),
                )
            )
    return found


@dataclass(frozen=True)
class PictureLink:
    asset_id: str
    title: str
    entity_id: str
    role: str


_PICTURE_ROLE = {
    "DEPICTS": "A picture of {name}",
    "SET_AT": "A picture of somewhere {name} is",
    "MAP_OF": "A map of {name}",
    "VOICE_OF": "A recording of {name}",
}


def picture_dependents(touched: Touched, links: Iterable[PictureLink]) -> list[Dependent]:
    """Pictures linked to a changed entry: what they show, and their accepted
    descriptions, are compared with the words (CON-004, CON-014)."""
    by_asset: dict[str, Dependent] = {}
    for link in links:
        if link.entity_id not in touched.entries:
            continue
        name = touched.entries[link.entity_id]
        reason = _PICTURE_ROLE.get(link.role, "A picture linked to {name}").format(name=name)
        current = by_asset.get(link.asset_id)
        if current is None:
            by_asset[link.asset_id] = Dependent(
                kind="picture",
                level="affected",
                id=link.asset_id,
                title=link.title,
                reasons=[reason, "What it shows is compared with the words of scenes"],
            )
        elif reason not in current.reasons:
            current.reasons.insert(0, reason)
    return list(by_asset.values())


@dataclass(frozen=True)
class StudioFinding:
    """A check or note the studio shows for a scene, in this line of the story."""

    plan_id: str
    title: str
    message: str
    # check (worked out without the assistant) or note (from the assistant)
    source: Literal["check", "note"]


def finding_dependents(
    touched: Touched, findings: Iterable[StudioFinding], names_of: Mapping[str, Sequence[str]]
) -> list[Dependent]:
    """Checks and notes in the studio whose words name a changed entry (by its name or
    another name), one row per scene. They are worked out again when it is next checked."""
    patterns = {
        entry_id: re.compile(
            r"(?<!\w)(" + "|".join(re.escape(name) for name in names if name) + r")(?!\w)",
            re.IGNORECASE,
        )
        for entry_id in touched.entries
        if (names := [n for n in names_of.get(entry_id, (touched.entries[entry_id],)) if n])
    }
    by_scene: dict[str, Dependent] = {}
    for finding in findings:
        if not any(pattern.search(finding.message) for pattern in patterns.values()):
            continue
        said = finding.message if len(finding.message) <= 160 else finding.message[:159] + "…"
        reason = (
            f"A check says: “{said}”" if finding.source == "check" else f"A note says: “{said}”"
        )
        current = by_scene.get(finding.plan_id)
        if current is None:
            by_scene[finding.plan_id] = Dependent(
                kind="finding",
                level="affected",
                id=finding.plan_id,
                title=finding.title,
                reasons=[reason],
                plan_id=finding.plan_id,
            )
        elif reason not in current.reasons:
            current.reasons.append(reason)
    for dependent in by_scene.values():
        dependent.count = len(dependent.reasons)
        if len(dependent.reasons) > 3:
            more = len(dependent.reasons) - 3
            dependent.reasons = [*dependent.reasons[:3], f"and {more} more"]
    return list(by_scene.values())


# ------------------------------------------------------------------------ the answer


def assemble(
    touched: Touched,
    *,
    plan: Sequence[Dependent],
    rules: Sequence[Dependent],
    drafts: Sequence[Dependent],
    texts: Sequence[Dependent],
    not_checked: Sequence[str],
    others: Sequence[Dependent] = (),
) -> Impact:
    order = {
        "scene": 0,
        "plan": 1,
        "thread": 2,
        "rule": 3,
        "draft": 4,
        "belief": 5,
        "event": 6,
        "picture": 7,
        "finding": 8,
        "scene_text": 9,
        "text": 10,
    }
    affected = sorted(
        [*plan, *rules, *drafts, *others], key=lambda d: (order[d.kind], d.title.casefold())
    )
    merged: dict[tuple[str, str], Dependent] = {}
    for dependent in texts:
        same = merged.get((dependent.kind, dependent.id))
        if same is None:
            merged[(dependent.kind, dependent.id)] = dependent
            continue
        same.reasons = _unique([*same.reasons, *dependent.reasons])
        same.count = max(same.count, dependent.count)
        if same.start is None:
            same.version_id, same.start, same.end = (
                dependent.version_id,
                dependent.start,
                dependent.end,
            )
    may_be = sorted(merged.values(), key=lambda d: (order[d.kind], -d.count, d.title.casefold()))
    gaps = list(not_checked)
    if len(affected) > MAX_DEPENDENTS or len(may_be) > MAX_DEPENDENTS:
        gaps.append(
            f"Only the first {MAX_DEPENDENTS} of each are listed; there are more than that."
        )
    return Impact(
        about=list(touched.about),
        affected=affected[:MAX_DEPENDENTS],
        may_be_affected=may_be[:MAX_DEPENDENTS],
        not_checked=gaps,
    )


def standing_gaps(touched: Touched) -> list[str]:
    """What the index never covers, said every time so the answer is not taken as whole."""
    gaps: list[str] = []
    if touched.entries:
        gaps.append(
            f"Writing that refers to {_and(sorted(touched.entries.values()))} without a name "
            "or alias the story bible knows, such as “she” or “the captain”."
        )
    if touched.new_entries:
        gaps.append("Writing is not searched for new entries until they are added.")
    gaps.append(
        "What the checks in the scene studio would find after the change, and notes that "
        "do not name it. They are worked out again the next time a scene is checked."
    )
    gaps.append(
        "Who learns it from whom, and what a character could work out from it: only "
        "beliefs recorded in the story bible are looked at."
    )
    return gaps


# ---------------------------------------------------- after the change (scratch copy)


def _condition_change(what: str, was: str, will: str) -> str:
    """How a condition would read after the change, in plain words."""
    if was == "met" and will == "not_met":
        return f"{what} would no longer be met"
    if was == "not_met" and will == "met":
        return f"{what} would now be met"
    return (
        f"{what} would be {_CONDITION_WORDS.get(will, will)} "
        f"instead of {_CONDITION_WORDS.get(was, was)}"
    )


_CONDITION_WORDS = {
    "met": "met",
    "not_met": "not met",
    "planned": "planned in an earlier scene",
    "unclear": "cannot be told",
    "unchecked": "in your own words, not checked",
}


def _condition_key(state: object) -> tuple[str, str, str]:
    return (
        str(getattr(state, "plan_id", "")),
        str(getattr(state, "when", "")),
        str(getattr(state, "reading", "")),
    )


def condition_changes(
    before: Sequence[object], after: Sequence[object], titles: Mapping[str, str]
) -> list[AfterChange]:
    """Scene conditions whose standing differs once the change is kept (``ConditionState``
    from the plan, worked out the same way over the story now and over the scratch copy).
    A condition is the same one when its scene, its "before" or "after" and its reading
    are; one only in the plan after the change is new, and one only before is gone."""
    then = {_condition_key(state): state for state in before}
    now = {_condition_key(state): state for state in after}
    found: list[AfterChange] = []
    for key in [*then, *(k for k in now if k not in then)]:
        plan_id, when, reading = key
        title = titles.get(plan_id, "A scene")
        old, new = then.get(key), now.get(key)
        side = "before" if when == "before" else "after"
        what = f"“{reading}” ({side} the scene)"
        if old is not None and new is not None:
            was = str(getattr(old, "status", ""))
            will = str(getattr(new, "status", ""))
            if was == will:
                continue
            found.append(
                AfterChange(
                    "condition",
                    plan_id,
                    title,
                    _condition_change(what, was, will),
                    now=_CONDITION_WORDS.get(was, was),
                    after=_CONDITION_WORDS.get(will, will),
                )
            )
        elif new is not None:
            will = str(getattr(new, "status", ""))
            found.append(
                AfterChange(
                    "condition",
                    plan_id,
                    title,
                    f"A new condition {what} would "
                    + (
                        "not be met"
                        if will == "not_met"
                        else f"be {_CONDITION_WORDS.get(will, will)}"
                    ),
                    after=_CONDITION_WORDS.get(will, will),
                )
            )
        elif old is not None:
            found.append(
                AfterChange(
                    "condition",
                    plan_id,
                    title,
                    f"The condition {what} would no longer be in the plan",
                    now=_CONDITION_WORDS.get(str(getattr(old, "status", "")), ""),
                )
            )
    return found[:MAX_DEPENDENTS]


class _NoStep:
    """A scene not in the reading order: it shows the reader nothing."""

    number = None
    shown: tuple[object, ...] = ()
    irony: tuple[str, ...] = ()
    withheld: tuple[str, ...] = ()
    repeated: tuple[str, ...] = ()
    flashback = False


def reader_changes(
    before: Sequence[object],
    after: Sequence[object],
    said_before: Callable[[str], str],
    said_after: Callable[[str], str],
) -> list[AfterChange]:
    """What the reader's guide would say differently, scene by scene (``ReaderStep`` over
    the story now and over the scratch copy): what the reader is shown or given a hint
    of, what they know that the viewpoint character does not, what the viewpoint
    character knows that is kept from the reader, a scene shown again, a flashback, and
    scenes that come into or leave the reading order. ``said_*`` say a fact in words."""
    then = {str(getattr(getattr(step, "scene", None), "id", "")): step for step in before}
    now = {str(getattr(getattr(step, "scene", None), "id", "")): step for step in after}
    found: list[AfterChange] = []

    def title(step: object) -> str:
        return str(getattr(getattr(step, "scene", None), "title", "") or "A scene")

    def shown(step: object) -> dict[str, str]:
        return {
            str(getattr(reveal, "fact_id", "")): str(getattr(reveal, "how", "shown"))
            for reveal in getattr(step, "shown", []) or []
        }

    def add(plan_id: str, step: object, words: str) -> None:
        found.append(AfterChange("reader", plan_id, title(step), words))

    for plan_id, step in now.items():
        old = then.get(plan_id)
        if old is None:
            add(plan_id, step, "It would come into the reading order")
            old = _NoStep()
        elif getattr(old, "number", None) != getattr(step, "number", None):
            add(
                plan_id,
                step,
                f"It would be scene {getattr(step, 'number', '?')} instead of "
                f"scene {getattr(old, 'number', '?')} in reading order",
            )
        was, will = shown(old), shown(step)
        for fact_id, how in will.items():
            verb = "shown" if how == "shown" else "given a hint of"
            if fact_id not in was:
                add(plan_id, step, f"The reader would be {verb}: {said_after(fact_id)}")
            elif was[fact_id] != how:
                add(plan_id, step, f"The reader would be {verb} instead: {said_after(fact_id)}")
        for fact_id in was:
            if fact_id not in will:
                add(plan_id, step, f"The reader would no longer learn: {said_before(fact_id)}")
        for name, words, say in (
            ("irony", "The reader would know, and the viewpoint character not", said_after),
            ("withheld", "The viewpoint character would know, kept from the reader", said_after),
            ("repeated", "It would show the reader again", said_after),
        ):
            gained = set(getattr(step, name, []) or []) - set(getattr(old, name, []) or [])
            for fact_id in sorted(gained):
                add(plan_id, step, f"{words}: {say(fact_id)}")
        for name, words in (
            ("irony", "No longer known to the reader and not to the viewpoint character"),
            ("withheld", "No longer kept from the reader"),
        ):
            lost = set(getattr(old, name, []) or []) - set(getattr(step, name, []) or [])
            for fact_id in sorted(lost):
                add(plan_id, step, f"{words}: {said_before(fact_id)}")
        if bool(getattr(old, "flashback", False)) != bool(getattr(step, "flashback", False)):
            add(
                plan_id,
                step,
                "It would be a flashback"
                if getattr(step, "flashback", False)
                else "It would no longer be a flashback",
            )
    for plan_id, step in then.items():
        if plan_id not in now:
            add(plan_id, step, "It would leave the reading order")
    return found[:MAX_DEPENDENTS]


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _and(names: Sequence[str]) -> str:
    names = list(names)
    if len(names) <= 1:
        return "".join(names)
    if len(names) > 3:
        return f"{', '.join(names[:3])} and others"
    return f"{', '.join(names[:-1])} and {names[-1]}"


__all__ = [
    "AfterChange",
    "condition_changes",
    "reader_changes",
    "PictureLink",
    "StudioFinding",
    "belief_dependents",
    "event_dependents",
    "finding_dependents",
    "picture_dependents",
    "Dependent",
    "Impact",
    "KeptDraft",
    "Mention",
    "StoryFacts",
    "Touched",
    "assemble",
    "draft_dependents",
    "own_text_dependents",
    "plan_dependents",
    "rule_dependents",
    "standing_gaps",
    "text_dependents",
    "touched_by",
    "touched_entry",
]
