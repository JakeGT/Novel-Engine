"""Manual probe for policy-bounded graph traversal against local Neo4j."""

from __future__ import annotations

import pprint

from backend.core.config import settings
from backend.graph.policies import get_policy
from backend.graph.traversal import context_traversal


def main() -> None:
    policy = get_policy("scene_generation")
    res = context_traversal.traverse(
        ["char_black_knight"],
        policy,
        workspace_id=settings.AUTH_LOCAL_WORKSPACE_ID,
        project_id=settings.AUTH_LOCAL_PROJECT_ID,
    )
    pprint.pprint(res)


if __name__ == "__main__":
    main()
