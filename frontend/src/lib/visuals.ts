import type { components } from '../api/schema'

export type ThemeId = components['schemas']['ThemeId']

export const THEME_OPTIONS: { value: ThemeId; label: string }[] = [
  { value: 'anime-manga', label: 'Anime / Manga' },
  { value: 'western-animation', label: 'Western Animation' },
  { value: 'realism', label: 'Realism' },
  { value: 'painterly', label: 'Painterly' },
]

export const THEME_LABELS: Record<string, string> = Object.fromEntries(
  THEME_OPTIONS.map((opt) => [opt.value, opt.label]),
)
