import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Fragment, memo, useCallback, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type ManuscriptData, type ManuscriptExportRequest } from '../api/client'
import { Badge, Button, EmptyState, ErrorNotice, Field, Loading } from '../components/ui'
import { plural } from '../lib/words'
import { scopedKey, useProject } from '../project'

type Grouping = 'beats_as_chapters' | 'arcs_as_chapters' | 'scenes_as_chapters'
type ExportFormat = ManuscriptExportRequest['format'] | 'print_pdf'
type TkMode = 'keep' | 'strip' | 'refuse_if_present'

const TK_SPLIT_RE =
  /(\[\[\s*TK(?:\s*[:\-–—]\s*[^\]\n]{0,300})?\s*\]\]|\[\s*TK(?:\s*[:\-–—]\s*[^\]\n]{0,300})?\s*\])/gi

function renderParagraph(text: string, highlightTk: boolean) {
  if (!highlightTk) return text
  const parts = text.split(TK_SPLIT_RE)
  return parts.map((part, idx) =>
    idx % 2 === 1 ? (
      <mark key={idx} className="tk-highlight">
        {part}
      </mark>
    ) : (
      <Fragment key={idx}>{part}</Fragment>
    ),
  )
}

interface ChaptersProps {
  chapters: NonNullable<ManuscriptData['chapters']>
  sceneBreak: string
  highlightTk: boolean
  canWrite: boolean
  base: string
  noteSceneId: string | null
  noteKind: 'note' | 'ripple'
  noteBody: string
  noteSavedFor: string | null
  savingNote: boolean
  saveNoteError: unknown
  onToggleNote: (sceneId: string) => void
  onChangeNoteKind: (kind: 'note' | 'ripple') => void
  onChangeNoteBody: (body: string) => void
  onSaveNote: (sceneId: string) => void
}

const ManuscriptChapters = memo(function ManuscriptChapters({
  chapters,
  sceneBreak,
  highlightTk,
  canWrite,
  base,
  noteSceneId,
  noteKind,
  noteBody,
  noteSavedFor,
  savingNote,
  saveNoteError,
  onToggleNote,
  onChangeNoteKind,
  onChangeNoteBody,
  onSaveNote,
}: ChaptersProps) {
  return (
    <>
      {chapters.map((ch, cIdx) => {
        const prevPart = cIdx > 0 ? chapters[cIdx - 1].part_title : null
        const showPart = Boolean(ch.part_title && ch.part_title !== prevPart)
        return (
          <section
            key={ch.number}
            id={`chapter-${ch.number}`}
            className="manuscript-chapter"
          >
            {showPart && (
              <p className="eyebrow" style={{ textAlign: 'center' }}>
                {ch.part_title}
              </p>
            )}
            <h3 className="manuscript-chapter-title">
              Chapter {ch.number}: {ch.title}
            </h3>
            {(ch.scenes ?? []).map((sc, sIdx) => (
              <div key={sc.plan_id}>
                {sIdx > 0 && (
                  <p className="manuscript-scene-break" aria-hidden="true">
                    {sceneBreak || ' '}
                  </p>
                )}
                <div className="row spread no-print" style={{ marginBottom: '0.5rem' }}>
                  <span className="muted small">
                    Scene {sc.scene_number}: {sc.title}
                    {sc.pov_name ? ` · ${sc.pov_name}` : ''}
                  </span>
                  <div className="actions">
                    {canWrite && (
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-expanded={noteSceneId === sc.plan_id}
                        onClick={() => onToggleNote(sc.plan_id)}
                      >
                        {noteSceneId === sc.plan_id ? 'Cancel note' : 'Add note'}
                      </Button>
                    )}
                    <Link className="btn ghost sm" to={`${base}/plan/${sc.plan_id}/write`}>
                      Open in Studio
                    </Link>
                  </div>
                </div>

                {noteSavedFor === sc.plan_id && (
                  <p className="hint no-print" role="status">
                    Saved to your Edit inbox.
                  </p>
                )}

                {noteSceneId === sc.plan_id && canWrite && (
                  <div
                    className="card quiet stack tight no-print"
                    style={{ marginBottom: '1rem' }}
                  >
                    <div className="actions" role="group" aria-label="Note type">
                      <Button
                        size="sm"
                        variant={noteKind === 'note' ? 'primary' : 'ghost'}
                        aria-pressed={noteKind === 'note'}
                        onClick={() => onChangeNoteKind('note')}
                      >
                        Margin comment
                      </Button>
                      <Button
                        size="sm"
                        variant={noteKind === 'ripple' ? 'primary' : 'ghost'}
                        aria-pressed={noteKind === 'ripple'}
                        onClick={() => onChangeNoteKind('ripple')}
                      >
                        Ripple note
                      </Button>
                    </div>
                    <Field label="Note for this scene">
                      {(props) => (
                        <textarea
                          {...props}
                          rows={2}
                          maxLength={4000}
                          value={noteBody}
                          placeholder="Write a reminder while reading…"
                          onChange={(e) => onChangeNoteBody(e.target.value)}
                        />
                      )}
                    </Field>
                    <div className="actions">
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={!noteBody.trim() || savingNote}
                        onClick={() => onSaveNote(sc.plan_id)}
                      >
                        {savingNote ? 'Saving…' : 'Save note'}
                      </Button>
                      <ErrorNotice error={saveNoteError} prefix="Could not save note" />
                    </div>
                  </div>
                )}

                {(sc.paragraphs ?? []).map((para, pIdx) => (
                  <p
                    key={pIdx}
                    className={`manuscript-paragraph ${pIdx === 0 ? 'first' : ''}`}
                  >
                    {renderParagraph(para, highlightTk)}
                  </p>
                ))}
              </div>
            ))}
          </section>
        )
      })}
    </>
  )
})

/**
 * Distraction-free Continuous Manuscript Reader & Multi-Format Book Exporter (ADR-031, WRT-006).
 */
export function ManuscriptPage() {
  const { scope, canWrite } = useProject()
  const client = useQueryClient()
  const base = `/projects/${scope.projectId}`

  const [grouping, setGrouping] = useState<Grouping>('beats_as_chapters')
  const [sceneBreak, setSceneBreak] = useState('* * *')
  const [highlightTk, setHighlightTk] = useState(true)
  const [tocOpen, setTocOpen] = useState(true)
  const [exportOpen, setExportOpen] = useState(false)

  // Export options
  const [format, setFormat] = useState<ExportFormat>('markdown')
  const [tkMode, setTkMode] = useState<TkMode>('strip')
  const [customTitle, setCustomTitle] = useState('')
  const [subtitle, setSubtitle] = useState('')
  const [authorName, setAuthorName] = useState('')
  const [epigraph, setEpigraph] = useState('')
  const [latexClass, setLatexClass] = useState<'book' | 'memoir'>('book')
  const [exportNotice, setExportNotice] = useState<string | null>(null)

  // Quick margin / ripple note state
  const [noteSceneId, setNoteSceneId] = useState<string | null>(null)
  const [noteKind, setNoteKind] = useState<'note' | 'ripple'>('note')
  const [noteBody, setNoteBody] = useState('')
  const [noteSavedFor, setNoteSavedFor] = useState<string | null>(null)

  const manuscriptQuery = useQuery({
    queryKey: scopedKey(scope, 'manuscript', grouping, sceneBreak),
    queryFn: () => api.manuscript(scope, { grouping, scene_break: sceneBreak }),
  })

  const exportMutation = useMutation({
    mutationFn: async () => {
      if (format === 'print_pdf') {
        window.print()
        return { printed: true, filename: '' }
      }
      const res = await api.exportManuscript(scope, {
        format,
        grouping,
        tk_mode: tkMode,
        scene_break: sceneBreak,
        title: customTitle.trim() || null,
        subtitle: subtitle.trim(),
        author_name: authorName.trim(),
        epigraph: epigraph.trim(),
        latex_class: latexClass,
      })
      const url = URL.createObjectURL(res.blob)
      try {
        const anchor = document.createElement('a')
        anchor.href = url
        anchor.download = res.filename
        document.body.appendChild(anchor)
        anchor.click()
        anchor.remove()
      } finally {
        window.setTimeout(() => URL.revokeObjectURL(url), 1_000)
      }
      return { printed: false, filename: res.filename }
    },
    onSuccess: (res) => {
      setExportNotice(
        res.printed ? 'Opened print dialog for PDF.' : `Downloaded ${res.filename}.`,
      )
    },
  })

  const saveNote = useMutation({
    mutationFn: (vars: { sceneId: string; body: string; kind: 'note' | 'ripple' }) =>
      api.createComment(scope, {
        target_kind: 'scene',
        target_id: vars.sceneId,
        body: vars.body,
        comment_kind: vars.kind,
      }),
    onSuccess: (_res, vars) => {
      setNoteSavedFor(vars.sceneId)
      setNoteBody('')
      setNoteSceneId(null)
      void client.invalidateQueries({ queryKey: scopedKey(scope, 'revision-inbox') })
      void client.invalidateQueries({
        queryKey: scopedKey(scope, 'comments', 'scene', vars.sceneId),
      })
    },
  })

  const handleToggleNote = useCallback((sceneId: string) => {
    setNoteSceneId((cur) => (cur === sceneId ? null : sceneId))
    setNoteSavedFor(null)
  }, [])

  const handleSaveNote = useCallback(
    (sceneId: string) => {
      const clean = noteBody.trim()
      if (!clean) return
      saveNote.mutate({ sceneId, body: clean, kind: noteKind })
    },
    [noteBody, noteKind, saveNote],
  )

  const data = manuscriptQuery.data
  const chapters = data?.chapters ?? []

  return (
    <div className="stack">
      <header className="page-head no-print">
        <div>
          <h1>Manuscript reader</h1>
          <p className="lede">
            Read your written scenes end to end with story-bible marks stripped cleanly, drop
            margin or ripple notes as you read, and compile publication-ready exports.
          </p>
        </div>
        <div className="actions">
          <Button
            size="sm"
            variant="ghost"
            aria-expanded={tocOpen}
            onClick={() => setTocOpen((v) => !v)}
          >
            {tocOpen ? 'Hide contents' : 'Show contents'}
          </Button>
          {data && data.written_scenes > 0 && (
            <Button
              variant="primary"
              icon="archive"
              aria-expanded={exportOpen}
              onClick={() => setExportOpen((v) => !v)}
            >
              {exportOpen ? 'Close export' : 'Export book'}
            </Button>
          )}
        </div>
      </header>

      <ErrorNotice error={manuscriptQuery.error} prefix="Could not load manuscript" />

      {data && data.written_scenes > 0 && (
        <div className="card quiet row spread no-print">
          <div className="actions">
            <Badge tone="neutral">{data.total_words.toLocaleString()} words</Badge>
            <Badge tone="neutral">
              {data.written_scenes}/{plural(data.total_scenes, 'scene')} written
            </Badge>
            <Badge tone="neutral">{plural(chapters.length, 'chapter')}</Badge>
            {data.tk_count > 0 && (
              <Link to={`${base}/revision-inbox`} className="badge warn">
                {data.tk_count} [TK] remaining
              </Link>
            )}
          </div>
          <div className="actions">
            <label className="small">
              Chapter grouping{' '}
              <select
                aria-label="Chapter grouping"
                value={grouping}
                onChange={(e) => setGrouping(e.target.value as Grouping)}
              >
                <option value="beats_as_chapters">Beats as chapters</option>
                <option value="arcs_as_chapters">Arcs as chapters</option>
                <option value="scenes_as_chapters">Each scene as a chapter</option>
              </select>
            </label>
            <label className="check small">
              <input
                type="checkbox"
                checked={highlightTk}
                onChange={(e) => setHighlightTk(e.target.checked)}
              />
              <span>Highlight [TK]</span>
            </label>
          </div>
        </div>
      )}

      {exportOpen && data && data.written_scenes > 0 && (
        <section className="card stack tight no-print" aria-labelledby="export-book-heading">
          <h2 id="export-book-heading">Compile &amp; export manuscript</h2>
          {data.tk_count > 0 && (
            <p className="notice warn" role="alert">
              <strong>Pre-flight check:</strong> {plural(data.tk_count, 'unfinished [TK] placeholder')}{' '}
              {data.tk_count === 1 ? 'remains' : 'remain'} in your draft. Choose whether to strip
              them, keep them, or block export until resolved in the{' '}
              <Link to={`${base}/revision-inbox`}>Edit inbox</Link>.
            </p>
          )}
          <div className="grid-2">
            <Field label="Export format">
              {(props) => (
                <select
                  {...props}
                  value={format}
                  onChange={(e) => {
                    setFormat(e.target.value as ExportFormat)
                    setExportNotice(null)
                  }}
                >
                  <option value="markdown">Markdown (.md)</option>
                  <option value="docx">Word DOCX — Clean book layout</option>
                  <option value="docx_manuscript">
                    Word DOCX — Standard Manuscript Format (Shunn)
                  </option>
                  <option value="epub">EPUB 3 e-book (.epub)</option>
                  <option value="latex">LaTeX book source (.tex)</option>
                  <option value="print_pdf">Print / Save as PDF</option>
                </select>
              )}
            </Field>
            <Field label="Unfinished [TK] handling">
              {(props) => (
                <select
                  {...props}
                  value={tkMode}
                  onChange={(e) => setTkMode(e.target.value as TkMode)}
                >
                  <option value="strip">Strip [TK] placeholders cleanly</option>
                  <option value="keep">Keep [TK] placeholders in output</option>
                  <option value="refuse_if_present">Refuse export if any [TK] remain</option>
                </select>
              )}
            </Field>
          </div>

          <div className="grid-2">
            <Field label="Book title">
              {(props) => (
                <input
                  {...props}
                  maxLength={240}
                  value={customTitle}
                  placeholder={data.title}
                  onChange={(e) => setCustomTitle(e.target.value)}
                />
              )}
            </Field>
            <Field label="Author name (optional)">
              {(props) => (
                <input
                  {...props}
                  maxLength={160}
                  value={authorName}
                  placeholder="Used on title page & Shunn running header"
                  onChange={(e) => setAuthorName(e.target.value)}
                />
              )}
            </Field>
          </div>

          <div className="grid-2">
            <Field label="Subtitle (optional)">
              {(props) => (
                <input
                  {...props}
                  maxLength={240}
                  value={subtitle}
                  onChange={(e) => setSubtitle(e.target.value)}
                />
              )}
            </Field>
            <Field label="Scene break ornament">
              {(props) => (
                <select
                  {...props}
                  value={sceneBreak}
                  onChange={(e) => setSceneBreak(e.target.value)}
                >
                  <option value="* * *">* * *</option>
                  <option value="#">#</option>
                  <option value="">Blank space</option>
                </select>
              )}
            </Field>
          </div>

          {format === 'latex' && (
            <Field label="LaTeX document class">
              {(props) => (
                <select
                  {...props}
                  value={latexClass}
                  onChange={(e) => setLatexClass(e.target.value as 'book' | 'memoir')}
                >
                  <option value="book">book (standard LaTeX)</option>
                  <option value="memoir">memoir (extended book typesetting)</option>
                </select>
              )}
            </Field>
          )}

          <Field label="Epigraph (optional)">
            {(props) => (
              <textarea
                {...props}
                rows={2}
                maxLength={600}
                value={epigraph}
                placeholder="Opening quote on the front matter page…"
                onChange={(e) => setEpigraph(e.target.value)}
              />
            )}
          </Field>

          <div className="actions">
            <Button
              variant="primary"
              disabled={exportMutation.isPending}
              onClick={() => exportMutation.mutate()}
            >
              {exportMutation.isPending
                ? 'Compiling…'
                : format === 'print_pdf'
                  ? 'Print / Save PDF'
                  : 'Download export'}
            </Button>
            {exportNotice && (
              <span className="hint" role="status">
                {exportNotice}
              </span>
            )}
          </div>
          <ErrorNotice error={exportMutation.error} prefix="Export failed" />
        </section>
      )}

      {manuscriptQuery.isLoading ? (
        <Loading>Compiling your manuscript…</Loading>
      ) : !data || chapters.length === 0 ? (
        <EmptyState icon="book" title="No written scenes to read yet">
          Save prose in at least one scene in the Scene Studio to read your manuscript continuously
          and export book files.
        </EmptyState>
      ) : (
        <div className={tocOpen ? 'manuscript-layout' : 'stack'}>
          {tocOpen && (
            <aside className="card quiet stack tight manuscript-toc" aria-label="Table of contents">
              <h2 className="small">Contents</h2>
              <ol className="stack tight" style={{ paddingLeft: '1.15rem', margin: 0 }}>
                {chapters.map((ch) => (
                  <li key={ch.number}>
                    <a href={`#chapter-${ch.number}`}>
                      <strong>
                        {ch.number}. {ch.title}
                      </strong>
                    </a>{' '}
                    <span className="muted small">({ch.words.toLocaleString()}w)</span>
                  </li>
                ))}
              </ol>
            </aside>
          )}

          <article className="card manuscript-paper" aria-label="Compiled manuscript">
            <header className="manuscript-chapter-title">
              <h2>{customTitle.trim() || data.title}</h2>
              {subtitle.trim() && <p className="muted">{subtitle.trim()}</p>}
              {authorName.trim() && <p className="small">by {authorName.trim()}</p>}
            </header>
            {epigraph.trim() && (
              <blockquote className="manuscript-epigraph">{epigraph.trim()}</blockquote>
            )}

            <ManuscriptChapters
              chapters={chapters}
              sceneBreak={data.scene_break}
              highlightTk={highlightTk}
              canWrite={canWrite}
              base={base}
              noteSceneId={noteSceneId}
              noteKind={noteKind}
              noteBody={noteBody}
              noteSavedFor={noteSavedFor}
              savingNote={saveNote.isPending}
              saveNoteError={saveNote.error}
              onToggleNote={handleToggleNote}
              onChangeNoteKind={setNoteKind}
              onChangeNoteBody={setNoteBody}
              onSaveNote={handleSaveNote}
            />
          </article>
        </div>
      )}
    </div>
  )
}
