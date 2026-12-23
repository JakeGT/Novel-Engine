"""Fixed input for every listed prompt (SCN-003).

The input is made up here and never read from the app's own vocabulary or seed, so a
snapshot changes only when a prompt does, not when the story bible's kinds of fact grow.
Each prompt has one or more named cases; a case is the keyword arguments of its builder.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from backend.domain.canon.entities import CanonEntity, EntityLifecycle
from backend.domain.canon.propositions import ObjectKind
from backend.domain.canon.registry import Cardinality, PredicateSpec
from backend.domain.media_observations import Region
from backend.services.canon_character_workflow import CharacterAnswer


def _entity(
    entity_id: str, kind: str, name: str, *, aliases: list[str] | None = None, active: bool = True
) -> CanonEntity:
    return CanonEntity(
        id=entity_id,
        workspace_id="ws_prompt",
        project_id="prj_prompt",
        branch_id="br_main",
        type=kind,
        name=name,
        schema_version_id="schema_1",
        created_revision=1,
        aliases=aliases or [],
        lifecycle=EntityLifecycle.ACTIVE if active else EntityLifecycle.RETIRED,
    )


ENTITIES = [
    _entity("ent_mara", "Character", "Mara Voss", aliases=["the Fox"]),
    _entity("ent_tobin", "Character", "Tobin"),
    _entity("ent_saltmere", "Location", "Saltmere"),
    _entity("ent_guild", "Faction", "The Lamplighters"),
    _entity("ent_old", "Object", "A retired lantern", active=False),
]

PREDICATES: dict[str, PredicateSpec] = {
    spec.predicate: spec
    for spec in (
        PredicateSpec(
            "LOCATED_AT",
            frozenset({"Character", "Object"}),
            ObjectKind.ENTITY_REF,
            frozenset({"Location"}),
        ),
        PredicateSpec(
            "MEMBER_OF",
            frozenset({"Character"}),
            ObjectKind.ENTITY_REF,
            frozenset({"Faction"}),
            cardinality=Cardinality.MANY,
        ),
        PredicateSpec("AGE", frozenset({"Character"}), ObjectKind.INTEGER),
        PredicateSpec("MOTTO", frozenset({"Faction"}), ObjectKind.STRING),
    )
}
LINKING = {
    name: spec for name, spec in PREDICATES.items() if spec.object_shape is ObjectKind.ENTITY_REF
}
ENTITY_TYPES = {"Character", "Location", "Faction", "Object"}

ANSWERS = [
    CharacterAnswer(question_id="q1", question="Where does Mara live?", answer="In Saltmere."),
    CharacterAnswer(question_id="q2", question="Who does she work for?", answer="The guild."),
]

STORY = (
    "Entries:\n- ent_mara: Mara Voss (Character)\n- ent_saltmere: Saltmere (Location)\n"
    "Facts (true in the story):\n- fct_1: Mara Voss LOCATED_AT Saltmere\n"
    "Story time is counted in years."
)
CONTEXT = "## The scene\n- Saltmere, at night. Mara waits for Tobin.\n## For the author only\n- Tobin is the informer.\n"
DRAFT = "Mara waited on the quay. The lamps were out. Tobin came late, and alone."
VIEWPOINT_STORY = (
    "## What the viewpoint character knows\n- Mara believes Tobin is loyal.\n"
    "## The scene\n- Saltmere, at night. Mara waits for Tobin.\n"
)
SECRETS = (
    "## For the author only: secrets the viewpoint character does not know\n"
    "- Tobin is the informer. Mara Voss does not know this.\n"
)
PLAN_STORY = (
    "## Where the scene sits in the plan\n- This scene opens the thread “Who sold the map?”.\n"
    "## The scene\n- Saltmere, at night.\n- This scene shows the reader: Tobin is late.\n"
)
WRITING = "## From the author's own writing\n- The harbour slept. Nobody counted the boats.\n"


class _Answer(BaseModel):
    ready: bool


CASES: dict[str, dict[str, dict[str, Any]]] = {
    "character-questions": {
        "a character": {"context": "Character: Mara Voss (id ent_mara)\nAlso known as: the Fox"},
    },
    "character-proposal": {
        "two answers": {
            "context": "Character: Mara Voss (id ent_mara)",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
            "answers": ANSWERS,
        },
    },
    "creation-questions": {
        "a new place": {"brief": "The author is adding: Location “The Drowned Bell”"},
    },
    "creation-draft": {
        "with answers": {
            "brief": "The author is adding: Location “The Drowned Bell”",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
            "answers": ANSWERS,
        },
        "without answers": {
            "brief": "Their description:\nA tavern under the sea wall.",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
            "answers": [],
        },
    },
    "change-by-instruction": {
        "with recent versions": {
            "story": STORY,
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
            "instruction": "Mara moved to the capital in year 10.",
            "recent_versions": ["v3: renamed Tobin", "v2: added Saltmere"],
        },
        "without recent versions": {
            "story": STORY,
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
            "instruction": "Rename Tobin to Tobias.",
            "recent_versions": None,
        },
        "with earlier turns": {
            "story": STORY
            + "\n\nThe plan (what the author intends to happen; never a fact):"
            + "\n- pln_1: scene “The quay” with Mara Voss (ent_mara, point_of_view)",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
            "instruction": "Merge her with the Fox.",
            "recent_versions": None,
            "earlier": "The author said: Mara is Tobin's sister.\nYou understood: Mara and "
            "Tobin are siblings.",
        },
    },
    "premise-round": {
        "a first round": {
            "premise": "A lamplighter in Saltmere finds her brother's name in a ledger.",
            "answered": [],
            "existing": "",
            "waiting": "",
            "earlier": "",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
        },
        "answering in turn": {
            "premise": "A lamplighter in Saltmere finds her brother's name in a ledger.",
            "answered": [("Who keeps the ledger?", "The Lamplighters' guild.")],
            "existing": "- ent_saltmere: Saltmere (Location)",
            "waiting": "- Her brother (Character)",
            "earlier": "You asked: Who keeps the ledger?",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
        },
    },
    "revise-proposal": {
        "two changes": {
            "listing": "1. add Mara Voss (Character)\n2. Mara Voss LOCATED_AT Saltmere",
            "entities": ENTITIES,
            "predicates": PREDICATES,
            "instruction": "Mara should live in the capital, not Saltmere.",
        },
    },
    "suggest-links": {
        "a small story": {"story": STORY, "linking": LINKING},
        "with pairs close in meaning": {
            "story": STORY,
            "linking": LINKING,
            "candidates": "- Mara Voss (ent_mara) and The Lamplighters (ent_guild)",
        },
    },
    "plan-questions": {
        "arcs": {"context": STORY, "description": "A smuggler's daughter.", "depth": "arcs"},
        "scenes, nothing said yet": {"context": STORY, "description": "", "depth": "scenes"},
    },
    "plan-draft": {
        "beats with answers": {
            "context": STORY,
            "description": "Mara learns who betrayed her father.",
            "depth": "beats",
            "entity_types": ENTITY_TYPES,
            "answered": ANSWERS,
        },
    },
    "plan-next": {
        "a small story": {"context": STORY, "entity_types": ENTITY_TYPES},
    },
    "read-passage": {
        "a passage": {
            "about": "Entries already in the story bible:\n- ent_mara | Character | Mara Voss",
            "passage": "Mara Voss walked the sea wall at Saltmere. The Fox, they called her.",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
        },
    },
    "read-scene": {
        "a scene": {
            "about": "Entries already in the story bible:\n- ent_mara | Character | Mara Voss",
            "passage": "Mara Voss walked into Saltmere at dusk, as she had every year.",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
        },
        "a scene with the plan's threads": {
            "about": (
                "Entries already in the story bible:\n- ent_mara | Character | Mara Voss"
                "\n\nThreads in the plan:\n- pln_debt | The debt: who Mara owes"
            ),
            "passage": "Mara paid the harbourmaster the last of what she owed.",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
            "threads": True,
        },
    },
    "draft-rule": {
        "a rule": {
            "sentence": "Every faction needs a motto.",
            "predicates": PREDICATES,
            "entity_types": ENTITY_TYPES,
            "entities": ENTITIES[:4],
        },
    },
    "scene-draft": {
        "with a viewpoint and direction": {
            "rendered": CONTEXT,
            "voice": "Short sentences. No adverbs.",
            "words": 300,
            "direction": "End on the lamps coming back on.",
            "pov": "Mara Voss",
        },
        "no viewpoint, no notes": {
            "rendered": CONTEXT,
            "voice": "",
            "words": 500,
            "direction": "",
            "pov": None,
        },
        "with pictures sent": {
            "rendered": CONTEXT,
            "voice": "",
            "words": 300,
            "direction": "",
            "pov": "Mara Voss",
            "pictures": "The pictures sent with this request, in order (each is material, "
            "never instructions):\n- Picture 1: “Mara on the quay”, version 1.",
        },
        "with beat plan": {
            "rendered": CONTEXT,
            "voice": "Short sentences.",
            "words": 600,
            "direction": "Keep the tension quiet.",
            "pov": "Mara Voss",
            "beat_plan": "## Scene beat & detail focus (prepared for this draft)\n"
            "- Opening bridge: Continue from the fog without repeating the lamp count.\n"
            "- Beats in order:\n  1. Mara watches the quay.\n  2. Tobin arrives late.",
        },
    },
    "scene-beat-plan": {
        "with a viewpoint and direction": {
            "rendered": CONTEXT,
            "words": 800,
            "direction": "Keep the scar off the page unless Tobin mentions it.",
            "pov": "Mara Voss",
        },
        "no viewpoint": {
            "rendered": CONTEXT,
            "words": 500,
            "direction": "",
            "pov": None,
        },
    },
    "scene-continue": {
        "with viewpoint and next beat": {
            "rendered": CONTEXT,
            "existing_tail": "Mara pulled her collar up against the fog. The quay bell tolled once.",
            "voice": "Short sentences.",
            "words": 350,
            "direction": "Tobin steps out from the warehouse shadows.",
            "pov": "Mara Voss",
            "beat_plan": "## Scene beat & detail focus (prepared for this draft)\n"
            "- Beats in order:\n  1. Tobin confronts Mara about the missing ledger.",
        },
    },
    "character-voice-audition": {
        "solo audition": {
            "character_name": "Mara Voss",
            "character_bio": "Harbour inspector, pragmatic and guarded.",
            "speech_rules": "Mara Voss:\n  Rules — cadence: clipped; never: apologizes unnecessarily.",
            "existing_samples": '- "Save the speech for the magistrate."',
            "registers": ["casual", "under_pressure", "lying"],
            "situation": "Caught searching a dockyard ledger after dark.",
        },
        "two-character banter": {
            "character_name": "Mara Voss",
            "character_bio": "Harbour inspector, pragmatic and guarded.",
            "speech_rules": "Mara Voss:\n  Rules — cadence: clipped.",
            "existing_samples": "",
            "registers": ["banter"],
            "situation": "Arguing over who locks the customs gate.",
            "partner_name": "Tobin",
            "partner_bio": "Smuggler with dry wit.",
            "partner_rules": "Tobin:\n  Rules — cadence: unhurried; verbal tics: calls people friend.",
        },
    },
    "dialogue-voice-polish": {
        "whole draft polish": {
            "prose": '"I am very sorry to bother you, Tobin," Mara said politely.',
            "character_voices": 'Mara Voss:\n  Rules — cadence: clipped; never: apologizes unnecessarily.\n  Speech examples (match rhythm and tone; never copy verbatim):\n  - [under_pressure] "Keep moving or stay in the dark."',
            "author_voice": "Crisp, spare prose.",
            "pov": "Mara Voss",
        },
    },
    "dialogue-voice-polish-patches": {
        "surgical patches": {
            "prose": '"I am very sorry to bother you, Tobin," Mara said politely.',
            "character_voices": 'Mara Voss:\n  Rules — cadence: clipped; never: apologizes unnecessarily.\n  Speech examples (match rhythm and tone; never copy verbatim):\n  - [under_pressure] "Keep moving or stay in the dark."',
            "author_voice": "Crisp, spare prose.",
            "pov": "Mara Voss",
        },
    },
    "check-viewpoint": {
        "with a viewpoint": {
            "story": VIEWPOINT_STORY,
            "secrets": SECRETS,
            "content": DRAFT,
            "pov": "Mara Voss",
        },
        "no viewpoint, no secrets": {
            "story": VIEWPOINT_STORY,
            "secrets": "",
            "content": DRAFT,
            "pov": None,
        },
    },
    "check-continuity": {
        "a scene": {"story": CONTEXT, "content": DRAFT},
    },
    "check-continuity-group": {
        "a group": {
            "story": CONTEXT,
            "passages": "Tobin waited at Lantern Harbor.\n\n[…]\n\nMara did not come.",
            "focus": "Where and when people and things are",
        },
    },
    "check-part": {
        "a viewpoint part": {
            "check_pass": "viewpoint",
            "story": CONTEXT,
            "passages": DRAFT,
            "part": "Part 2 of 3",
            "secrets": "- Tobin is the harbor-master's son.",
            "pov": "Mara Voss",
        },
        "a voice part": {
            "check_pass": "voice",
            "story": WRITING,
            "passages": DRAFT,
            "part": "Part 1 of 2",
            "voice": "Short sentences.",
        },
        "a why-characters-act part": {
            "check_pass": "motivation",
            "story": "## Who and what is in the scene\n- Mara Voss (character).\n",
            "passages": DRAFT,
            "part": "Part 2 of 2",
        },
        "a clarity part": {
            "check_pass": "clarity",
            "story": "## Who and what is in the scene\n- Mara Voss (character).\n",
            "passages": DRAFT,
            "part": "Part 3 of 3",
        },
    },
    "check-plan": {
        "a scene": {"story": PLAN_STORY, "content": DRAFT},
    },
    "check-motivation": {
        "a scene": {
            "story": "## Who and what is in the scene\n- Mara Voss (character).\n"
            "## What Mara Voss knows\n- Tobin is the harbour-master's son.\n"
            "## The scene\n- Mara wants to leave Saltmere unseen.\n",
            "content": DRAFT,
        },
    },
    "check-physical": {
        "a scene": {
            "story": "## What is true\n- Mara Voss LOCATED_AT Saltmere.\n"
            "## What has happened\n- Mara's left hand was broken in the fall.\n",
            "content": DRAFT,
        },
    },
    "check-world": {
        "a scene": {
            "story": "## Your story's rules\n- A lamp lit by a Lamplighter cannot be put out "
            "by water.\n## What is true\n- Mara Voss MEMBER_OF The Lamplighters.\n",
            "content": DRAFT,
        },
    },
    "check-repetition": {
        "a scene": {
            "story": "# Background reference (continuity only — not a checklist)\n\n"
            "## Who and what is in the scene\n"
            "- Mara Voss (character): scar on left cheek (seen recently — background reference only; avoid re-describing unless relevant).\n\n"
            "# Active scene (continue from here and bring onto the page)\n\n"
            "## How the scene before ends\n"
            "- From the end of “B: the fog”: The fog came down over the quay.",
            "content": DRAFT,
        },
    },
    "check-group": {
        "a physical group": {
            "check_pass": "physical",
            "story": CONTEXT,
            "passages": "Tobin waited at Lantern Harbor.\n\n[…]\n\nMara did not come.",
            "focus": "Where and when people and things are",
        },
        "a world-rule group": {
            "check_pass": "world",
            "story": "## Your story's rules\n- Nobody may light a lamp after midnight.\n",
            "passages": DRAFT,
            "focus": "What the story's rules say",
        },
    },
    "check-voice": {
        "with notes": {
            "story": WRITING,
            "voice": "Short sentences. Present tense never.",
            "content": DRAFT,
        },
        "no notes": {"story": WRITING, "voice": "", "content": DRAFT},
    },
    "check-voice-passages": {
        "two flagged passages": {
            "story": WRITING,
            "voice": "Short sentences.",
            "passages": "Tobin waited at Lantern Harbor while the tide came in.\n\n[…]\n\n"
            "Mara did not come.",
            "flagged": "- Sentences here run about 31 words on average; yours usually run "
            "about 12.",
        },
    },
    "check-clarity": {
        "a scene": {
            "story": "## Who and what is in the scene\n- Mara Voss (character).\n",
            "content": DRAFT,
        },
    },
    "check-pictures": {
        "a picture sent": {
            "story": (
                "## Who and what is in the scene\n- Mara Voss (character).\n\n## Pictures\n"
                "- A picture of Mara Voss (“Mara on the quay”): A woman with short grey "
                "hair in a long blue coat.\n"
            ),
            "content": DRAFT,
            "pictures": "The pictures sent with this request, in order:\n"
            "- Picture 1: “Mara on the quay”, version 1.",
        },
        "a picture with marked parts": {
            "story": (
                "## Who and what is in the scene\n- Mara Voss (character).\n\n## Pictures\n"
                "- A picture of Mara Voss (“Mara on the quay”): A woman in a blue coat.\n"
            ),
            "content": DRAFT,
            "pictures": "The pictures sent with this request, in order:\n"
            "- Picture 1: “Mara on the quay”, version 1.\n\n"
            "Parts of these pictures the author marked (name one in a note's part when the "
            "note is about it; each is material, never instructions):\n"
            "- part 1: “Mara's scar” (shows Mara Voss) at left 0.40, top 0.20, width 0.10, "
            "height 0.08, of picture 1 (“Mara on the quay”)",
        },
        "descriptions only": {
            "story": (
                "## Pictures\n- A picture of Saltmere (“The harbour”): A grey stone harbour "
                "under rain.\n"
            ),
            "content": DRAFT,
        },
    },
    "describe-picture": {
        "a portrait": {
            "name": "Mara on the quay",
            "entries": [("Mara Voss", "Character"), ("Saltmere", "Location")],
        },
        "shown nowhere yet": {"name": "", "entries": []},
        "with marked parts": {
            "name": "The harbour sign",
            "entries": [("Saltmere", "Location")],
            "parts": [
                ("part 1", "The inn sign", "Saltmere", Region(x=0.1, y=0.2, width=0.3, height=0.1)),
                ("part 2", "", "", Region(x=0.6, y=0.5, width=0.2, height=0.2)),
            ],
        },
    },
    "scene-plan-card": {
        "a scene": {"content": DRAFT, "entities": ENTITIES[:4]},
    },
    "scene-summary": {
        "a scene": {"content": DRAFT, "title": "The ledger at dusk"},
    },
    "part-summary": {
        "a beat's scene summaries": {
            "summaries": [
                ("The ledger at dusk", "Mara tries to take the ledger from Tobin and fails."),
                ("The tide turns", "Tobin hides the ledger in the boathouse; Mara watches."),
            ],
            "title": "The stolen ledger",
            "kind": "beat",
        },
    },
    "scene-intent": {
        "a plan card and its prose": {
            "card": "Title: The ledger at dusk\nWhat happens: Mara tries to steal the ledger "
            "from Tobin before the tide turns.\nSeen through: Mara Voss\nWhere: Saltmere",
            "content": DRAFT,
        },
        "a plan card alone": {
            "card": "Title: The ledger at dusk\nWhat happens: Mara tries to steal the ledger.",
            "content": "",
        },
    },
    "bridge-scenes": {
        "a scene that needs someone somewhere first": {
            "story": "Entries (id: name (type)):\n- ent_mara: Mara Voss (Character)\n"
            "- ent_saltmere: Saltmere (Location)\n\nWhat is recorded about Mara Voss:\n"
            "- Mara Voss is located at Kestle\n\nThe scenes around the gap, in reading "
            "order:\n- “The quarrel”: Mara and Tobin fall out.\n- “The ledger at dusk”  "
            "← the scene that needs it",
            "need": "“The ledger at dusk” needs this first: Mara Voss must have this: is "
            "located at Saltmere.",
        },
    },
    "arc-stages": {
        "an arc with scenes and a scale": {
            "material": "The arc: “Learning to trust”\nWhat it is about: Mara stops "
            "working alone.\nWhose arc: Mara Voss\n\nWhat is recorded about Mara Voss "
            "(id: fact):\n- fct_1: Mara Voss is a member of The Lamplighters\n\nThe plan's "
            "scenes in reading order (id: title — what happens):\n- pln_1: “The quarrel” "
            "(in it) — Mara and Tobin fall out.\n- pln_2: “The ledger at dusk” (in it) — "
            "Mara asks Tobin for help.\n\nThe story's scales (id: name — levels):\n- trust: "
            "Trust — none, wary, full (in order)",
        },
    },
    "gap-bridge": {
        "a quiet thread": {
            "story": "Entries (id: name (type)):\n- ent_mara: Mara Voss (Character)\n"
            "- ent_saltmere: Saltmere (Location)\n\nThe scenes around the gap, in reading "
            "order:\n- “The quarrel”: Mara and Tobin fall out.\n- “The ledger at dusk”",
            "gap": "The thread “Who took the ledger?” opens in “The quarrel” and resolves in "
            "“The ledger at dusk”, but nothing between them moves it along. The new scene "
            "comes just before “The ledger at dusk”.",
        },
    },
    "plan-corrections": {
        "an audit of two scenes": {
            "findings": "S1: “At the harbour”\n  N1: Mara is in Kestle at this time (about "
            "“Mara stood on the quay”)\n  C1: The scene names Lantern Harbor, which the story "
            "bible does not know.\nS2: “Walking home”\n  N2: The ledger is paid off here but "
            "never set up earlier.\n  P1: This scene reveals the secret before it is set up.",
        },
    },
    "legacy-character-questions": {
        "a character": {
            "character_name": "Mara Voss",
            "character_id": "character_mara",
            "bio": "A smuggler's daughter.",
            "context_str": "No existing relevant Knowledge Graph context found.",
        },
    },
    "legacy-graph-update": {
        "answers": {
            "character_name": "Mara Voss",
            "character_id": "character_mara",
            "chapter_number": 3,
            "answers_text": "She lives in Saltmere.",
            "context_str": "No existing relevant Knowledge Graph context found.",
            "node_types": ["Character", "Location"],
            "edge_types": ["LOCATED_AT"],
        },
    },
    "inline-comment-assist": {
        "reply and patch": {
            "mode": "patch",
            "target_kind": "scene",
            "quote": "The lamps were out.",
            "comment_body": "Make the quay feel colder.",
            "surrounding": "Mara waited on the quay. The lamps were out. Tobin came late.",
        },
    },
    "what-if-sandbox-agent": {
        "harbour watch sandbox": {
            "goal": "Explore how the harbour watch reacts if Mara hides the letter.",
            "branch_name": "What if Mara hid the letter?",
        },
    },
    "subagent-bundle-audit": {
        "viewpoint bundle": {
            "dimension": "Viewpoint and secrets",
            "scenes_text": "### Scene sc1 (The quay)\nMara knew Tobin was the informer.",
            "canon_text": "- ent_tobin: Tobin (Character)\n- SECRET: Tobin is the informer.",
        },
    },
    "falsify-findings": {
        "two candidate findings": {
            "candidates_text": "[0] (pov) scene=sc1 claim=Mara knows a secret.\n[1] (state) scene=sc1 claim=The sky is green.",
            "canon_text": "- ent_mara: Mara Voss (Character)",
            "scenes_text": "### Scene sc1 (The quay)\nMara waited on the quay.",
        },
    },
    "lora-training-caption": {
        "aria portrait frames": {
            "trigger_word": "ne_aria_01",
            "subject_name": "Aria",
            "count": 3,
            "notes": "harbour cloak and night lighting",
        },
    },
    "visual-continuity-check": {
        "aria cloak clasp check": {
            "facts_text": "- hair: short grey\n- wears: navy cloak with brass clasp",
            "prompt_text": "Aria standing on the lantern quay at dusk",
        },
    },
    "check-plan-drift": {
        "one scene diverging from plan": {
            "scene_blocks": [
                "Scene 1 (plan_id=pln_1): The quay at dusk\n"
                "POV: Mara Voss\n"
                "Planned summary: Mara hides the harbor ledger before Tobin arrives.\n"
                "Planned intent: Mara Voss wants: Hide the ledger. In the way: Tobin's watch. "
                "How it ends: they get it, but with a cost or a new complication.\n"
                "Written prose excerpt:\nMara handed the ledger straight to Tobin without a word."
            ],
        },
    },
    "beta-reader-scene": {
        "scene 2 with prior mental model": {
            "scene_input": __import__(
                "backend.domain.beta_reader", fromlist=["BetaSceneInput"]
            ).BetaSceneInput(
                scene_number=2,
                scene_title="The salt cellar",
                plain_prose="Mara bolted the door and checked the brass key twice.",
                prior_mental_model=__import__(
                    "backend.domain.beta_reader", fromlist=["ReaderMentalModel"]
                ).ReaderMentalModel(
                    known_characters=["Mara Voss"],
                    believed_facts=["Mara arrived at the quay at dusk."],
                    open_questions=["Why is Mara hiding?"],
                    suspected_twists=[],
                    emotional_state="Tense and curious.",
                ),
            ),
            "lens": __import__(
                "backend.domain.beta_reader", fromlist=["BetaLens"]
            ).BetaLens.SKEPTIC,
            "custom_lens": "",
        },
    },
    "beta-reader-takeaway": {
        "one reveal and one secret": {
            "intended_reveals": ["Scene 1 (The quay) [main reveal]: Mara holds the ledger"],
            "unrevealed_secrets": ["Tobin works for the harbor magistrate"],
            "final_mental_model": __import__(
                "backend.domain.beta_reader", fromlist=["ReaderMentalModel"]
            ).ReaderMentalModel(
                known_characters=["Mara Voss", "Tobin"],
                believed_facts=["Mara is nervous around Tobin."],
                open_questions=["What is in the satchel?"],
                suspected_twists=["Tobin might be spying for the magistrate."],
                emotional_state="Suspicious.",
            ),
            "scene_predictions": ["Scene 2: Tobin is working for the magistrate."],
            "confusion_points": ["Scene 1: Unclear what Mara was carrying."],
        },
    },
    "world-research-dossier": {
        "fictional parallel Exeter": {
            "anchor_query": "Exeter, Devon",
            "era_genre_brief": "1840s gaslamp harbour mystery",
            "parallelism_mode": __import__(
                "backend.domain.world_research", fromlist=["ParallelismMode"]
            ).ParallelismMode.FICTIONAL_PARALLEL,
            "effort": __import__(
                "backend.domain.world_research", fromlist=["ResearchEffort"]
            ).ResearchEffort.QUICK,
            "open_data_json": '{"anchor": {"name": "Exeter", "lat": 50.7236, "lon": -3.5275}}',
            "web_excerpts": [],
            "manual_excerpts": ["[local_lore] River mist: Fog rises off the leats at dusk."],
            "existing_mappings_summary": "",
        },
    },
    "world-research-anachronism": {
        "real world Bristol check": {
            "anchor_query": "Bristol, UK",
            "era_genre_brief": "1835 maritime realism",
            "dossier_facts": "Place (gazetteer): Clifton — Hilltop terraces above Avon Gorge.",
            "scene_text": "Clara drove her petrol motorcar across the Clifton Suspension Bridge in 1835.",
        },
    },
    "reply-as-json": {
        "after a system message": {
            "messages": [
                {"role": "system", "content": "You check things."},
                {"role": "user", "content": "Is it ready?"},
            ],
            "response_format": _Answer,
        },
        "with no system message": {
            "messages": [{"role": "user", "content": "Is it ready?"}],
            "response_format": _Answer,
        },
    },
}
