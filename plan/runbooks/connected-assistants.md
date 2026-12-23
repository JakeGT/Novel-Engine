# Connected assistants and access keys (QRY-003, MCP-001)

Other assistants (Claude Desktop, Claude Code, Cursor, ChatGPT, Codex, and custom MCP agents) connect to a
story through `/mcp` with an access key that a member made under **People → Other assistants**.
This runbook covers connecting an assistant, choosing granular permission scopes, using stateful SSE
streaming and resumable jobs, and responding if a key leaks or is refused. ADR-024 (access keys) and
ADR-033 (full remote-control stateful SSE MCP) have the full design.

## Connecting an assistant

1. Under **People**, in **Other assistants**, name the key after the assistant or computer that
   will use it, pick how long it works, choose the permission scopes it needs, and (hosted) one
   story or every story you can read in the workspace.
2. **Make access key.** The key and a block of settings are shown once. Copy the settings into the
   assistant's MCP settings (`mcpServers`), for example Claude Desktop's
   `claude_desktop_config.json`, Cursor's `mcp.json`, or for Claude Code:

   ```text
   claude mcp add --transport http novel-engine https://<your site>/mcp \
     --header "Authorization: Bearer <the key>"
   ```

3. Ask the assistant to inspect or work on your story. Under the key, **Show use** lists what it
   asked for, by tool/resource kind, over the last 30 days (counts only: what it read or wrote is
   never logged).

## Granular permission scopes & lifetime caps

Every key starts with `read_only` and adds only the scopes you explicitly opt into. Even if a key
was minted with broader scopes earlier, **every single MCP request re-checks the key and the
holder's live workspace role** — demoting or removing a member narrows or revokes their keys
immediately.

| Scope | What it allows | Who may mint it | Max lifetime |
| --- | --- | --- | --- |
| `read_only` *(base)* | Read stories, bible (with POV `as_known_by` filtering), plan, scenes, voices, beat sheets, comments, edit inbox, pacing, timeline, history, context packs, rules, checks, impact preview, passages, research notes, world dossiers, parallel map, beta reports, visual styles/drafts, jobs, MCP Resources, and MCP Prompts | Any member | 365 days |
| `suggest_canon` | Queue canon proposals (`suggest_changes`, origin `machine`) and prose patches (`propose_prose_patch`) in Review | Editor or Owner | 365 days |
| `studio_write` | Save scene draft text, edit beat sheets, manage character voice profiles/samples, and create/resolve inline comments & ripple notes | Editor or Owner | 365 days |
| `research_and_jobs` | Run opt-in web/world research, drafting/beat/voice jobs, deterministic & deep/subagent audits, beta reader runs, What-If sandbox agents, read-back extraction, and picture drafts | Editor or Owner | **180 days** |
| `manage_projects` | Create stories, create/compare What-If branches, and compile/export manuscripts | Editor or Owner | **180 days** |
| `commit_canon` | Approve/reject per-operation review decisions (`review_proposal`), commit proposals (`commit_proposal`), and roll back revisions (`revert_commit`) through PostgreSQL `MutationService` + validator | **Workspace Owner only** (explicit confirmation required in UI) | **30 days** |

### What stays strictly outside MCP (web-UI only)

Zero MCP tools exist for workspace deletion, inviting/removing members or changing roles, reading
or rotating provider API keys, minting or withdrawing access keys, modifying hosted content-safety
settings, or uploading raw binaries (LoRA training image ZIPs, archive restore bundles).

## Stateful Streamable HTTP + SSE streaming & disconnect recovery

`/mcp` supports both backwards-compatible single-POST JSON-RPC 2.0 requests and stateful Streamable
HTTP sessions (`Mcp-Session-Id`):

- **Session lifecycle:** Send `initialize` on `POST /mcp` to receive an `Mcp-Session-Id` header.
  Authenticated `GET /mcp` opens a server-sent event stream for the session; authenticated
  `DELETE /mcp` closes the session.
- **Progress streaming for long jobs:** Sending `Accept: text/event-stream` on `POST /mcp` (or
  including `params._meta.progressToken`) streams `notifications/progress` frames over SSE while
  durable jobs run (`draft_scene`, `run_world_research_dossier`, `run_deep_audit`,
  `run_subagent_audit`, `run_beta_reader`, `run_what_if_agent`, `generate_visual_draft`, etc.).
- **Resumable background jobs:** Every long-running tool creates a durable Novel Engine job and
  emits its `job_id` in the very first progress frame. If the assistant's SSE connection drops, the
  job continues safely; call `get_job_status`, `list_jobs`, or `cancel_job` after reconnecting.

## MCP Resources & Prompts

- **Read-only Resources (`resources/list`, `resources/templates/list`, `resources/read`):**
  - `novel://stories`
  - `novel://stories/{story_id}/bible` (supports `?as_known_by=<entity_id>` to exclude secret
    aliases, attributes, and beliefs inaccessible to that POV character)
  - `novel://stories/{story_id}/plan`
  - `novel://stories/{story_id}/manuscript`
  - `novel://stories/{story_id}/revision-inbox`
  - `novel://stories/{story_id}/dossiers/{dossier_id}`
- **Reusable Authoring Prompts (`prompts/list`, `prompts/get`):**
  - `bootstrap-parallel-world`
  - `draft-scene-with-voices`
  - `revise-chapter-pass`

## Hosted and local boundaries

- **Hosted**: `/mcp` is public behind TLS, like the rest of the site. The key is the boundary; a
  browser page from any other address is refused (403). Keys are workspace data: deleting a story
  removes its keys, deleting a workspace removes all of them.
- **Local**: the key is checked the same way. Keep the API on this machine (`make api` starts
  uvicorn on 127.0.0.1, its default; do not add `--host 0.0.0.0`); an assistant on the same
  computer reaches `http://127.0.0.1:8000/mcp` (or the Vite address in development, which forwards
  `/mcp`). Only pages served from this machine may call it from a browser.

## A key has leaked

1. **People → Other assistants → Withdraw** on that key. It stops working on the very next request
   and immediately drops any active SSE session using that key (nothing is cached). An owner can
   withdraw anyone's key in the workspace.
2. Make a new key and paste its settings into the assistant.
3. See what it was used for: **Show use** on the withdrawn key, and the workspace audit
   (`access_key.created`, `access_key.revoked`):

   ```sql
   SELECT created_at, actor_user_id, action, target_id, detail
   FROM audit_events
   WHERE target_type = 'access_key' ORDER BY created_at DESC LIMIT 50;
   ```

   (Run with `docker compose exec -T postgres psql -U novel -d novel_engine` on the hosted stack.)
4. Check **Review** for unexpected suggestions, and if the leaked key had `commit_canon`, audit all
   decisions made by that key and undo any unwanted revision cleanly from **History** (every
   `commit_canon` approval/commit records `machine_approved = TRUE` and `approved_by_key_id`):

   ```sql
   SELECT rd.mutation_id, rd.operation_id, rd.decision, rd.approved_by_key_id, rd.created_at
   FROM review_decisions rd
   WHERE rd.machine_approved = TRUE AND rd.approved_by_key_id = '<key id>'
   ORDER BY rd.created_at DESC;
   ```

The key format (`nvlpat_` and 49 letters and digits) is in the CI secret scan
(`make secret-scan`), so a key committed to this repository fails the check. GitHub and other
scanners can be given the same pattern.

## An assistant is refused

| What the assistant reports | Why | What to do |
|---|---|---|
| 401 "An access key from Novel Engine is required." | No `Authorization: Bearer` header, or not a key in the right form | Paste the settings again; check the header survived |
| 401 "That access key does not work." | Mistyped, or from another site | Make a new key |
| 401 "…has expired" | Past its end date | Make a new key |
| 401 "…was withdrawn" | Withdrawn by its holder or an owner, or its holder lost access to the workspace or story (removing a member withdraws their keys at once, and re-adding them does not bring the keys back), or their account was closed (the key's row in People says which) | Make a new key, if the person should still have access |
| 403 | A browser page from another address | Use the assistant's own MCP settings, not a web page |
| 404 "Unknown MCP session." | Stale or closed `Mcp-Session-Id` header | Re-run `initialize` to open a new session |
| 429 "Too many requests with this key" | More than 120 calls a minute | Wait a minute; the assistant is looping |
| 429 "Too many attempts with keys that do not work" | 30 failed keys (unknown, withdrawn or expired) from one address in a minute | Wait a minute, then fix the key |
| 413 | A request over 1 MB | The assistant sent too much in one call; split the request |
| 400 with code -32022 | The assistant asked for a protocol version this server does not speak | Update the assistant; supported versions are in the error |
| A tool answers that the key lacks a required scope | Key was minted without that scope, or holder's live role was demoted | Mint a key with the needed scope (requires editor/owner, or owner for `commit_canon`) |

An assistant that tries to sign in through OAuth gets 404 from `/.well-known/oauth-*` with a
sentence saying to use an access key: give it the bearer header instead.

## Checks

- Logs: `mcp.request` events carry the method, tool/resource metric, key id, workspace and outcome;
  never what was asked or answered.
  `docker compose logs server | grep '"mcp.request"' | tail`
- Active keys and scopes per workspace:

  ```sql
  SELECT workspace_id, scopes, count(*) FROM access_keys
  WHERE revoked_at IS NULL AND expires_at > now() GROUP BY workspace_id, scopes;
  ```

None of this has been rehearsed against live external MCP clients on the hosted site yet; record the
first real client rehearsal in `plan/phase-2-evidence.md`.
