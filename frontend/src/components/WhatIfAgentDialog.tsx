import { useMutation } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { api } from '../api/client'
import { useProject } from '../project'
import { Button, Dialog, ErrorNotice, Field } from './ui'

/** Launch a bounded autonomous exploration inside a fresh What-If branch (ADR-027). */
export function WhatIfAgentDialog({
  onClose,
  onStarted,
}: {
  onClose: () => void
  onStarted?: (result: { job_id: string; what_if_id: string; branch_name: string }) => void
}) {
  const { scope } = useProject()
  const [title, setTitle] = useState('')
  const [goal, setGoal] = useState('')
  const [maxRoundsText, setMaxRoundsText] = useState('6')
  const [problem, setProblem] = useState<string | null>(null)

  const parsedRounds = Math.max(1, Math.min(20, Math.round(Number(maxRoundsText)) || 6))

  const start = useMutation({
    mutationFn: () =>
      api.startWhatIfAgent(scope, {
        title: title.trim(),
        goal: goal.trim(),
        max_rounds: parsedRounds,
      }),
    onSuccess: (res) => {
      onStarted?.(res)
      onClose()
    },
  })

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    if (!goal.trim()) {
      setProblem('Describe what you want the assistant to explore.')
      return
    }
    setProblem(null)
    start.mutate()
  }

  return (
    <Dialog title="Try a what-if with the assistant" onClose={onClose}>
      <form className="stack" onSubmit={onSubmit} noValidate>
        <p className="muted small">
          This starts a fresh what-if branch so your main story stays untouched. Any partial work
          stays in the what-if if you stop early.
        </p>
        <Field label="Name for the what-if (optional)">
          {(props) => (
            <input
              {...props}
              data-autofocus
              value={title}
              maxLength={120}
              placeholder="What if Mara refused the guild?"
              onChange={(event) => setTitle(event.target.value)}
            />
          )}
        </Field>
        <Field label="What should the assistant explore?" error={problem}>
          {(props) => (
            <textarea
              {...props}
              rows={3}
              value={goal}
              maxLength={4000}
              placeholder="Work out how the harbour watch changes if Mara hides the letter."
              onChange={(event) => setGoal(event.target.value)}
            />
          )}
        </Field>
        <Field label="Maximum steps">
          {(props) => (
            <input
              {...props}
              type="number"
              min={1}
              max={20}
              value={maxRoundsText}
              onChange={(event) => setMaxRoundsText(event.target.value)}
              onBlur={() => setMaxRoundsText(String(parsedRounds))}
            />
          )}
        </Field>
        <ErrorNotice error={start.error} prefix="Could not start what-if run" />
        <div className="actions end">
          <Button type="button" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={start.isPending}>
            {start.isPending ? 'Starting…' : 'Start exploration'}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
