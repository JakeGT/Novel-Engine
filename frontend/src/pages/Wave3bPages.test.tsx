import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { expectAccessible, mockApi, renderInProject } from '../test/harness'
import { BetaReaderPage } from './BetaReaderPage'
import { PacingPage } from './PacingPage'
import { RevisionInboxPage } from './RevisionInboxPage'

afterEach(() => vi.unstubAllGlobals())

describe('Wave 3B author workflow pages', () => {
  it('renders RevisionInboxPage with [TK] markers and ripple notes accessibly', async () => {
    const user = userEvent.setup()
    const api = mockApi({
      'GET /plan': {
        items: [
          {
            id: 'pln_1',
            kind: 'scene',
            title: 'Lantern Quay',
            summary: '',
            position: 1,
            refs: [],
            sets_up: [],
            pays_off: [],
            details: {},
            conditions: [],
            created_revision: 1,
          },
        ],
        open: [],
        conditions: [],
      },
      'GET /revision-inbox': {
        branch_id: null,
        tk_count: 1,
        open_ripple_count: 1,
        open_comment_count: 0,
        resolved_count: 0,
        tk_markers: [
          {
            id: 'tk:pln_1:10:1',
            plan_id: 'pln_1',
            scene_number: 1,
            scene_title: 'Lantern Quay',
            source_id: 'src_1',
            version_id: 'ver_1',
            start: 10,
            end: 30,
            line_number: 2,
            raw: '[TK: check brass lock]',
            note: 'check brass lock',
            snippet: 'Mara checked the [TK: check brass lock] before dusk.',
          },
        ],
        ripple_notes: [
          {
            id: 'cmt_1',
            comment_kind: 'ripple',
            status: 'open',
            target_kind: 'scene',
            target_id: 'pln_1',
            target_label: 'Lantern Quay',
            scene_number: 1,
            origin_target_kind: 'scene',
            origin_target_id: 'pln_2',
            origin_label: 'Salt Cellar',
            body: 'Plant the cellar key earlier.',
            quote: '',
            start: 0,
            end: 0,
            reply_count: 0,
            open_patch_count: 0,
            created_at: '2026-12-23T09:00:00Z',
            updated_at: '2026-12-23T09:00:00Z',
          },
        ],
        comments: [],
      },
      'POST /comments/cmt_1/resolve': { id: 'cmt_1', status: 'resolved' },
    })

    const { container } = renderInProject(<RevisionInboxPage />, {
      path: 'revision-inbox',
      at: 'revision-inbox',
    })
    expect(await screen.findByRole('heading', { level: 1, name: 'Edit inbox' })).toBeInTheDocument()
    expect(await screen.findByText('[TK: check brass lock]')).toBeInTheDocument()
    expect(screen.getByText('Plant the cellar key earlier.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Jump to passage' })).toHaveAttribute(
      'href',
      '/projects/prj_1/plan/pln_1/write?at=10-30',
    )

    await user.click(screen.getByRole('button', { name: 'Resolve' }))
    expect(api.find('POST', '/comments/cmt_1/resolve')).toHaveLength(1)
    await expectAccessible(container)
  })

  it('renders PacingPage with POV gap warning and reverse outline accessibly', async () => {
    const user = userEvent.setup()
    mockApi({
      'GET /pacing': {
        total_scenes: 2,
        written_scenes: 2,
        total_words: 1450,
        avg_scene_words: 725,
        overall_dialogue_share: 0.34,
        total_tk_markers: 1,
        pov_balance: [
          {
            entity_id: 'ent_mara',
            name: 'Mara Voss',
            scene_count: 2,
            written_scene_count: 2,
            word_count: 1450,
            word_share: 1.0,
            max_gap_scenes: 0,
            longest_gap_after_scene: null,
            gap_warning: false,
          },
        ],
        arcs: [],
        beats: [],
        alerts: [
          {
            kind: 'quiet_streak',
            severity: 'info',
            message: '3 consecutive reflective scenes (Scenes 1–3).',
            scene_numbers: [1, 2, 3],
          },
        ],
        scenes: [
          {
            plan_id: 'pln_1',
            scene_number: 1,
            title: 'Lantern Quay',
            arc_id: null,
            arc_title: 'Act I',
            beat_id: null,
            beat_title: null,
            pov_entity_id: 'ent_mara',
            pov_name: 'Mara Voss',
            written: true,
            words: 725,
            dialogue_share: 0.34,
            sentence_mean: 14.2,
            pace_tag: 'balanced',
            outcome: 'yes_but',
            planned_goal: 'Hide the ledger',
            planned_obstacle: 'Harbor patrol',
            planned_summary: 'Mara hides the ledger.',
            written_summary: 'Mara slipped the oilskin parcel beneath the quay planks.',
            tk_count: 1,
            open_comments: 0,
            open_checks: 0,
          },
        ],
      },
      'POST /pacing/plan-drift': {
        model: 'test-model',
        prompt_version: 'check-plan-drift/1',
        scenes_checked: 1,
        summary: 'Scene 1 tracks the plan with one minor wording shift.',
        findings: [],
      },
    })

    const { container } = renderInProject(<PacingPage />, { path: 'pacing', at: 'pacing' })
    expect(await screen.findByRole('heading', { level: 1, name: /Pacing & reverse outline/ })).toBeInTheDocument()
    expect(await screen.findByText('1,450')).toBeInTheDocument()
    expect(screen.getByText('Mara hides the ledger.')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Check plan vs. prose drift' }))
    expect(await screen.findByText(/Scene 1 tracks the plan/)).toBeInTheDocument()
    await expectAccessible(container)
  })

  it('renders BetaReaderPage saved run takeaway diff and scene reactions accessibly', async () => {
    mockApi({
      'GET /plan': { items: [], open: [], conditions: [] },
      'GET /beta-reader/runs': {
        items: [
          {
            id: 'btr_1',
            branch_id: null,
            job_id: 'job_1',
            lens: 'skeptic',
            custom_lens: '',
            scope_kind: 'whole',
            scope_id: null,
            status: 'completed',
            model: 'test-model',
            scene_count: 1,
            scenes_completed: 1,
            mental_model: { known_characters: ['Mara Voss'] },
            takeaway_report: null,
            created_at: '2026-12-23T09:00:00Z',
            updated_at: '2026-12-23T09:01:00Z',
            completed_at: '2026-12-23T09:01:00Z',
          },
        ],
      },
      'GET /beta-reader/runs/btr_1': {
        run: {
          id: 'btr_1',
          branch_id: null,
          job_id: 'job_1',
          lens: 'skeptic',
          custom_lens: '',
          scope_kind: 'whole',
          scope_id: null,
          status: 'completed',
          model: 'test-model',
          scene_count: 1,
          scenes_completed: 1,
          mental_model: { known_characters: ['Mara Voss'] },
          takeaway_report: {
            missed_reveals: [
              {
                fact_or_reveal: 'Mara holds the harbor ledger',
                scene_number: 1,
                explanation: 'Only described as a parcel on the page.',
              },
            ],
            telegraphed_twists: [],
            landed_reveals: [],
            unintended_confusions: [],
            overall_verdict: 'Strong tension; clarify the parcel identity.',
          },
          created_at: '2026-12-23T09:00:00Z',
          updated_at: '2026-12-23T09:01:00Z',
          completed_at: '2026-12-23T09:01:00Z',
        },
        notes: [
          {
            id: 'btn_1',
            run_id: 'btr_1',
            plan_id: 'pln_1',
            scene_number: 1,
            scene_title: 'Lantern Quay',
            source_id: 'src_1',
            version_id: 'ver_1',
            summary_reaction: 'Moody harbor opening with immediate stakes.',
            emotional_arc: 'Cautious suspense',
            questions_raised: ['What is inside the parcel?'],
            predictions: ['A guard will search the quay.'],
            confusion_points: [],
            highlights: ['Rain-slick pier detail'],
            engagement_score: 4,
            mental_model_snapshot: {},
            created_at: '2026-12-23T09:00:30Z',
          },
        ],
      },
    })

    const { container } = renderInProject(<BetaReaderPage />, {
      path: 'beta-reader',
      at: 'beta-reader',
    })
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Simulated beta reader' }),
    ).toBeInTheDocument()
    expect(await screen.findByText(/Strong tension; clarify the parcel identity/)).toBeInTheDocument()
    expect(screen.getByText('Mara holds the harbor ledger')).toBeInTheDocument()
    expect(screen.getByText('Moody harbor opening with immediate stakes.')).toBeInTheDocument()
    await expectAccessible(container)
  })
})
