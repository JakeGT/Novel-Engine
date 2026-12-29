import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import {
  api,
  type AccessKey,
  type AccessKeyScope,
  type CreatedAccessKey,
  type Project,
} from '../api/client'
import { clientConfig } from '../lib/accessKeys'
import { fullDate, timeAgo } from '../lib/time'
import { Badge, Button, ConfirmDialog, ErrorNotice, Field, Loading } from './ui'

/** How long a key lasts: three months unless the person says otherwise; never over a year. */
const LIFETIMES: { days: number; label: string }[] = [
  { days: 30, label: '30 days' },
  { days: 90, label: '90 days' },
  { days: 180, label: '6 months' },
  { days: 365, label: '1 year' },
]

const SCOPE_ORDER: AccessKeyScope[] = [
  'read_only',
  'suggest_canon',
  'studio_write',
  'research_and_jobs',
  'manage_projects',
  'commit_canon',
]

const SCOPE_MAX_DAYS: Record<AccessKeyScope, number> = {
  read_only: 365,
  suggest_canon: 365,
  studio_write: 365,
  research_and_jobs: 180,
  manage_projects: 180,
  commit_canon: 30,
}

const SCOPE_SHORT_LABELS: Record<AccessKeyScope, string> = {
  read_only: 'reads',
  suggest_canon: 'suggests',
  studio_write: 'studio writes',
  research_and_jobs: 'research & jobs',
  manage_projects: 'stories & exports',
  commit_canon: 'commits canon',
}

const STOPPED_BECAUSE: Record<string, string> = {
  holder: 'Withdrawn',
  owner: 'Withdrawn by an owner',
  access_lost: 'Stopped: its holder no longer has access',
  account_closed: 'Stopped: its holder’s account is closed',
}

/** What each thing an assistant can ask for is called here (use is counted, never content). */
const TOOL_WORDS: Record<string, string> = {
  list_stories: 'Listed stories',
  search_entries: 'Searched the story bible',
  read_entry: 'Read entries',
  list_plan: 'Read the plan',
  read_scene: 'Read scenes',
  timeline: 'Read the timeline',
  record_history: 'Read history',
  open_reviews: 'Listed suggestions waiting',
  suggest_changes: 'Suggested changes',
  get_scene_context: 'Read scene context',
  search_passages: 'Searched passages',
  list_rules: 'Read story rules',
  run_checks: 'Ran continuity checks',
  impact_preview: 'Checked change impact',
  list_comments: 'Read inline comments',
  get_revision_inbox: 'Read the edit inbox',
  get_pacing: 'Read pacing summary',
  list_what_ifs: 'Listed what-if branches',
  list_research_notes: 'Read research notes',
  get_world_dossier: 'Read world research dossiers',
  get_parallel_map: 'Read the parallel world map',
  get_character_voice: 'Read character voice profiles',
  get_beat_sheet: 'Read beat sheets',
  list_beta_runs: 'Listed beta reader runs',
  get_beta_run: 'Read beta reader reports',
  list_visuals_and_loras: 'Read picture styles and drafts',
  list_jobs: 'Listed background jobs',
  get_job_status: 'Checked background job status',
  save_scene_text: 'Saved scene text',
  propose_prose_patch: 'Suggested prose patches',
  add_inline_comment: 'Added inline comments',
  resolve_inline_comment: 'Resolved inline comments',
  upsert_beat_sheet: 'Updated beat sheets',
  upsert_character_voice: 'Updated character voices',
  manage_voice_sample: 'Managed voice samples',
  harvest_voice_samples: 'Collected voice samples',
  web_research_search: 'Searched the web for research',
  web_research_fetch: 'Fetched web research pages',
  save_research_note: 'Saved research notes',
  run_world_research_dossier: 'Ran world research dossiers',
  seed_world_dossier_to_review: 'Sent world dossiers to Review',
  draft_scene: 'Drafted scenes',
  generate_beat_sheet: 'Generated beat sheets',
  polish_scene_voices: 'Polished scene voices',
  audition_character_voice: 'Auditioned character voices',
  run_deep_audit: 'Ran deep continuity audits',
  run_subagent_audit: 'Ran multi-pass audits',
  run_readback_extract: 'Read scenes back into Review',
  run_beta_reader: 'Ran simulated beta reader',
  run_what_if_agent: 'Ran what-if sandbox assistant',
  generate_visual_draft: 'Generated picture drafts',
  cancel_job: 'Cancelled background jobs',
  create_story: 'Created stories',
  create_what_if: 'Created what-if branches',
  compare_what_if: 'Compared what-if branches',
  compile_manuscript: 'Compiled manuscript exports',
  review_proposal: 'Reviewed canon proposals',
  commit_proposal: 'Committed canon proposals',
  revert_commit: 'Undid canon commits',
  'resources/read': 'Read story resources',
  'prompts/get': 'Loaded assistant prompts',
  unknown: 'Asked for something that does not exist',
}

function keyScopes(key: AccessKey): AccessKeyScope[] {
  if (key.scopes && key.scopes.length > 0) return key.scopes
  return key.may_suggest ? ['read_only', 'suggest_canon'] : ['read_only']
}

function maxDaysFor(scopes: AccessKeyScope[]): number {
  return Math.min(...scopes.map((scope) => SCOPE_MAX_DAYS[scope] ?? 365))
}

function describeScopes(scopes: AccessKeyScope[]): string {
  const extras = scopes.filter((scope) => scope !== 'read_only')
  if (extras.length === 0) return 'reads only'
  if (extras.length === 1 && extras[0] === 'suggest_canon') return 'reads and suggests'
  return `reads · ${extras.map((scope) => SCOPE_SHORT_LABELS[scope] ?? scope).join(', ')}`
}

function status(key: AccessKey): { label: string; tone: 'ok' | 'warn' | 'neutral' } {
  if (key.status === 'active') {
    return {
      label: `Works until ${new Date(key.expires_at).toLocaleDateString(undefined, { dateStyle: 'medium' })}`,
      tone: 'ok',
    }
  }
  if (key.status === 'expired') return { label: 'Expired', tone: 'warn' }
  return { label: STOPPED_BECAUSE[key.revoked_reason ?? 'holder'] ?? 'Withdrawn', tone: 'neutral' }
}

function KeyUse({ workspaceId, keyId }: { workspaceId: string | null; keyId: string }) {
  const uses = useQuery({
    queryKey: ['access-key-uses', workspaceId, keyId],
    queryFn: () => api.accessKeyUses(workspaceId, keyId),
  })
  if (uses.isPending) return <Loading>Loading…</Loading>
  if (uses.error) return <ErrorNotice error={uses.error} prefix="Could not load its use" />
  const totals = new Map<string, { calls: number; refused: number }>()
  for (const use of uses.data ?? []) {
    const total = totals.get(use.tool) ?? { calls: 0, refused: 0 }
    totals.set(use.tool, { calls: total.calls + use.calls, refused: total.refused + use.refused })
  }
  if (totals.size === 0) return <p className="muted small">Not used in the last 30 days.</p>
  return (
    <table className="key-use">
      <caption className="sr-only">Use in the last 30 days</caption>
      <thead>
        <tr>
          <th scope="col">What it did</th>
          <th scope="col">Times</th>
          <th scope="col">Refused</th>
        </tr>
      </thead>
      <tbody>
        {[...totals.entries()].map(([tool, total]) => (
          <tr key={tool}>
            <td>{TOOL_WORDS[tool] ?? tool}</td>
            <td>{total.calls}</td>
            <td>{total.refused}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/**
 * Access keys for other assistants (QRY-003, MCP-001, ADR-033): make one for this story (or every
 * story) with granular scopes, see when each was last used, and withdraw it. The key and the
 * settings that hold it are shown once, right after it is made, and never again.
 */
export function AccessKeys({
  workspaceId,
  projectId,
  projectName,
  canWrite,
  canAdmin = false,
  hosted,
}: {
  workspaceId: string | null
  projectId: string
  projectName?: string | null
  canWrite: boolean
  canAdmin?: boolean
  hosted: boolean
}) {
  const queryClient = useQueryClient()
  const keysKey = ['access-keys', workspaceId]
  const keys = useQuery({ queryKey: keysKey, queryFn: () => api.listAccessKeys(workspaceId) })
  const projects = useQuery({
    queryKey: ['projects', workspaceId],
    queryFn: () => api.listProjects(workspaceId as string),
    enabled: hosted && Boolean(workspaceId),
  })
  const names = new Map((projects.data ?? []).map((project: Project) => [project.id, project.name]))
  const storyName = projectName ?? names.get(projectId) ?? null

  const [name, setName] = useState('My assistant')
  const [stories, setStories] = useState<'this' | 'all'>('this')
  const [extraScopes, setExtraScopes] = useState<AccessKeyScope[]>([])
  const [confirmCommit, setConfirmCommit] = useState(false)
  const [days, setDays] = useState(90)
  const [made, setMade] = useState<CreatedAccessKey | null>(null)
  const [copied, setCopied] = useState<'key' | 'config' | null>(null)
  const [withdrawing, setWithdrawing] = useState<AccessKey | null>(null)
  const [showingUse, setShowingUse] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  const [tried, setTried] = useState(false)

  const selectedScopes: AccessKeyScope[] = SCOPE_ORDER.filter(
    (scope) => scope === 'read_only' || extraScopes.includes(scope),
  )
  const hasCommitCanon = selectedScopes.includes('commit_canon')
  const maxDays = maxDaysFor(selectedScopes)
  const effectiveDays = Math.min(days, maxDays)
  const availableLifetimes = LIFETIMES.filter((item) => item.days <= maxDays)

  const toggleScope = (scope: AccessKeyScope, checked: boolean) => {
    const nextExtras = checked
      ? [...new Set([...extraScopes, scope])]
      : extraScopes.filter((item) => item !== scope)
    const nextScopes: AccessKeyScope[] = ['read_only', ...nextExtras]
    const nextMax = maxDaysFor(nextScopes)
    setExtraScopes(nextExtras)
    if (scope === 'commit_canon' && !checked) {
      setConfirmCommit(false)
    }
    if (days > nextMax) {
      setDays(nextMax)
    }
  }

  const create = useMutation({
    mutationFn: () =>
      api.createAccessKey(workspaceId, {
        name: name.trim(),
        project_id: stories === 'this' ? projectId : null,
        may_suggest: selectedScopes.includes('suggest_canon'),
        scopes: selectedScopes,
        expires_in_days: effectiveDays,
      }),
    onSuccess: async (result) => {
      setMade(result)
      setCopied(null)
      setSaid(null)
      setConfirmCommit(false)
      setTried(false)
      await queryClient.invalidateQueries({ queryKey: keysKey })
    },
  })
  const withdraw = useMutation({
    mutationFn: (key: AccessKey) => api.revokeAccessKey(workspaceId, key.id),
    onSuccess: async (_result, key) => {
      setWithdrawing(null)
      setSaid(`“${key.name}” no longer works.`)
      if (made?.access_key.id === key.id) setMade(null)
      await queryClient.invalidateQueries({ queryKey: keysKey })
    },
  })

  const nameMissing = tried && !name.trim()
  const commitUnconfirmed = tried && hasCommitCanon && !confirmCommit

  const onCreate = (event: FormEvent) => {
    event.preventDefault()
    setTried(true)
    if (!name.trim()) return
    if (hasCommitCanon && !confirmCommit) return
    setMade(null)
    create.mutate()
  }
  const copy = async (what: 'key' | 'config', text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(what)
    } catch {
      // Clipboard access can be refused; the text is on screen to copy by hand.
      setCopied(null)
    }
  }
  const where = (key: AccessKey) => {
    if (key.project_id === null) return 'Every story you can read here'
    if (key.project_id === projectId) return storyName ? `This story (${storyName})` : 'This story'
    return names.get(key.project_id) ?? 'Another story'
  }

  return (
    <section className="card" aria-labelledby="access-keys-heading">
      <div className="card-head">
        <div>
          <h2 id="access-keys-heading">Other assistants</h2>
          <p className="muted small">
            Connect an assistant you already use — such as Claude, Cursor, or ChatGPT — over MCP
            (including live streaming updates for long jobs). Choose exactly what each key may do.
            Workspace settings, members, and provider API keys always stay in the web app.
          </p>
        </div>
      </div>

      <form className="stack" onSubmit={onCreate} noValidate aria-label="Make an access key">
        <div className="grid-2">
          <Field
            label="Name"
            hint="Say which assistant or computer will use it, so you can tell keys apart."
            error={nameMissing ? 'Give the key a name.' : undefined}
          >
            {(props) => (
              <input
                {...props}
                maxLength={100}
                autoComplete="off"
                value={name}
                onChange={(event) => setName(event.target.value)}
              />
            )}
          </Field>
          <Field
            label="Works for"
            hint={
              maxDays < 365
                ? `Capped at ${maxDays} days for the permissions you picked.`
                : 'After this it stops working; you can make a new one.'
            }
          >
            {(props) => (
              <select
                {...props}
                value={effectiveDays}
                onChange={(event) => setDays(Number(event.target.value))}
              >
                {availableLifetimes.map((item) => (
                  <option key={item.days} value={item.days}>
                    {item.label}
                  </option>
                ))}
              </select>
            )}
          </Field>
        </div>
        {hosted && (
          <fieldset className="stack tight">
            <legend>Which stories</legend>
            <label className="check">
              <input
                type="radio"
                name="key-stories"
                checked={stories === 'this'}
                onChange={() => setStories('this')}
              />
              <span>{storyName ? `Only this story (${storyName})` : 'Only this story'}</span>
            </label>
            <label className="check">
              <input
                type="radio"
                name="key-stories"
                checked={stories === 'all'}
                onChange={() => setStories('all')}
              />
              <span>Every story you can read in this workspace</span>
            </label>
          </fieldset>
        )}
        <fieldset className="stack tight">
          <legend>What it may do</legend>
          <label className="check">
            <input type="checkbox" checked disabled readOnly />
            <span>
              Read only (always included)
              <span className="muted small" style={{ display: 'block' }}>
                Read stories, story bible, plan, scenes, voices, comments, pacing, dossiers, and
                jobs.
              </span>
            </span>
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={extraScopes.includes('suggest_canon')}
              disabled={!canWrite}
              onChange={(event) => toggleScope('suggest_canon', event.target.checked)}
            />
            <span>
              Read and suggest changes
              <span className="muted small" style={{ display: 'block' }}>
                {canWrite
                  ? 'Suggestions and prose patches go to Review. Nothing changes until you keep them.'
                  : 'Only someone who can change the story can allow this.'}
              </span>
            </span>
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={extraScopes.includes('studio_write')}
              disabled={!canWrite}
              onChange={(event) => toggleScope('studio_write', event.target.checked)}
            />
            <span>
              Write in Studio
              <span className="muted small" style={{ display: 'block' }}>
                Save scene drafts, beat sheets, character voices, and inline comments.
              </span>
            </span>
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={extraScopes.includes('research_and_jobs')}
              disabled={!canWrite}
              onChange={(event) => toggleScope('research_and_jobs', event.target.checked)}
            />
            <span>
              Run research, drafting, and checks (up to 6 months)
              <span className="muted small" style={{ display: 'block' }}>
                Run web and world research, drafting jobs, continuity checks, beta reader runs, and
                picture drafts.
              </span>
            </span>
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={extraScopes.includes('manage_projects')}
              disabled={!canWrite}
              onChange={(event) => toggleScope('manage_projects', event.target.checked)}
            />
            <span>
              Manage stories and exports (up to 6 months)
              <span className="muted small" style={{ display: 'block' }}>
                Create stories, manage what-if branches, and export manuscripts.
              </span>
            </span>
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={hasCommitCanon}
              disabled={!canAdmin}
              onChange={(event) => toggleScope('commit_canon', event.target.checked)}
            />
            <span>
              Approve and commit canon changes (owner only, up to 30 days)
              <span className="muted small" style={{ display: 'block' }}>
                {canAdmin
                  ? 'Approve, commit, or undo canon changes through the standard review checks. Every change records this key and can be undone.'
                  : 'Only a workspace owner can allow approving and committing canon changes.'}
              </span>
            </span>
          </label>
        </fieldset>

        {hasCommitCanon && (
          <div className="notice warn stack tight" role="note">
            <p>
              <strong>High-trust key (max 30 days):</strong> This key can approve, commit, and undo
              canon changes directly through the standard validator. Every decision is marked with
              this key in History so you can inspect or undo it. Workspace administration and
              provider API keys remain locked to the web app.
            </p>
            <label className="check">
              <input
                type="checkbox"
                checked={confirmCommit}
                aria-invalid={commitUnconfirmed}
                aria-describedby={commitUnconfirmed ? 'commit-confirm-error' : undefined}
                onChange={(event) => setConfirmCommit(event.target.checked)}
              />
              <span>
                I understand this key can approve and commit canon changes for up to 30 days.
              </span>
            </label>
            {commitUnconfirmed && (
              <p id="commit-confirm-error" className="error-text" role="alert">
                Confirm that you want this key to approve and commit canon changes.
              </p>
            )}
          </div>
        )}

        <div className="actions">
          <Button variant="primary" type="submit" disabled={create.isPending}>
            {create.isPending ? 'Making the key…' : 'Make access key'}
          </Button>
        </div>
        <ErrorNotice error={create.error} prefix="The key was not made" />
      </form>

      {made && (
        <div className="notice ok access-key-made" role="status">
          <p>
            <strong>Copy this key now.</strong> It is shown only once and cannot be shown again.
            This key ({describeScopes(keyScopes(made.access_key))}) reaches{' '}
            {made.access_key.project_id ? 'this story' : 'your stories here'}, so keep it like a
            password.
          </p>
          <Field label="Access key">
            {(props) => (
              <input
                {...props}
                className="mono"
                readOnly
                value={made.key}
                onFocus={(event) => event.target.select()}
              />
            )}
          </Field>
          <div className="actions">
            <Button onClick={() => void copy('key', made.key)}>
              {copied === 'key' ? 'Key copied' : 'Copy key'}
            </Button>
          </div>
          <p>
            To connect an assistant, add this to its MCP settings (in Claude Desktop, Claude Code,
            Cursor and most others it goes under <code>mcpServers</code> — works with live updates
            and single requests):
          </p>
          <Field label="Settings for your assistant">
            {(props) => (
              <textarea
                {...props}
                className="mono"
                readOnly
                rows={11}
                value={clientConfig(made.key)}
                onFocus={(event) => event.target.select()}
              />
            )}
          </Field>
          <div className="actions">
            <Button onClick={() => void copy('config', clientConfig(made.key))}>
              {copied === 'config' ? 'Settings copied' : 'Copy settings'}
            </Button>
            <Button variant="ghost" onClick={() => setMade(null)}>
              Done, hide key
            </Button>
          </div>
        </div>
      )}

      <h3 className="key-list-heading">Your keys{hosted ? ' and others’ you manage' : ''}</h3>
      {keys.isPending && <Loading>Loading…</Loading>}
      <ErrorNotice error={keys.error} prefix="Could not load access keys" />
      {keys.isSuccess && keys.data.length === 0 && <p className="muted">No keys yet.</p>}
      <ul className="rows">
        {(keys.data ?? []).map((key) => {
          const state = status(key)
          const working = key.status === 'active'
          const scopes = keyScopes(key)
          return (
            <li className={`row access-key${working ? '' : ' stopped'}`} key={key.id}>
              <span className="grow">
                <strong>{key.name}</strong>
                {!key.mine && key.holder_name && (
                  <span className="muted"> · {key.holder_name}’s</span>
                )}
                <span className="muted small" style={{ display: 'block' }}>
                  {where(key)} · {describeScopes(scopes)} · ends in …{key.hint}
                </span>
                <span
                  className="muted small"
                  style={{ display: 'block' }}
                  title={key.last_used_at ? fullDate(key.last_used_at) : undefined}
                >
                  {key.last_used_at ? `Last used ${timeAgo(key.last_used_at)}` : 'Not used yet'} ·
                  made {timeAgo(key.created_at)}
                </span>
              </span>
              {scopes.includes('commit_canon') && <Badge tone="warn">Commits canon</Badge>}
              <Badge tone={state.tone}>{state.label}</Badge>
              <Button
                size="sm"
                variant="ghost"
                aria-expanded={showingUse === key.id}
                aria-label={`${showingUse === key.id ? 'Hide' : 'Show'} use of ${key.name}`}
                onClick={() => setShowingUse(showingUse === key.id ? null : key.id)}
              >
                {showingUse === key.id ? 'Hide use' : 'Show use'}
              </Button>
              {working && (
                <Button
                  size="sm"
                  variant="danger-quiet"
                  aria-label={`Withdraw ${key.name}`}
                  onClick={() => setWithdrawing(key)}
                >
                  Withdraw
                </Button>
              )}
              {showingUse === key.id && (
                <div className="key-use-wrap">
                  <KeyUse workspaceId={workspaceId} keyId={key.id} />
                </div>
              )}
            </li>
          )
        })}
      </ul>
      {said && (
        <p className="notice ok" role="status" style={{ marginTop: '0.75rem' }}>
          {said}
        </p>
      )}
      {withdrawing && (
        <ConfirmDialog
          title={`Withdraw “${withdrawing.name}”?`}
          confirmLabel="Withdraw key"
          keepLabel="Keep it"
          busy={withdraw.isPending}
          error={withdraw.error}
          onCancel={() => {
            withdraw.reset()
            setWithdrawing(null)
          }}
          onConfirm={() => withdraw.mutate(withdrawing)}
        >
          <p>
            Any assistant using it stops reaching your story straight away. This cannot be undone,
            but you can make a new key. Suggestions it already made stay in Review.
          </p>
        </ConfirmDialog>
      )}
    </section>
  )
}
