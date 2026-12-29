# 09 — CSS, UI & Accessibility Slop

AI coding agents frequently generate interfaces that pass visual glance tests on light-mode desktop screens while breaking keyboard navigation, screen readers, design tokens, dark/print modes, and plain-language product tone.

---

## SLOP-062 · Inline Style Soup Bypassing Design System Classes & Tokens

Sprinkles `style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', marginTop: '1rem', border: '1px solid #ddd' }}` across JSX instead of using the stylesheet's layout classes (`.row`, `.spread`, `.stack`, `.grid-2`, `.card`, `.panel`) and CSS custom properties (`var(--line)`, `var(--ink-soft)`, `var(--surface)`).

```tsx
// SLOP
<div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px', borderBottom: '1px solid #e5e7eb' }}>
  ...
</div>
```

```tsx
// CLEAN — uses existing design-system utilities and CSS tokens
<div className="row spread">
  ...
</div>
```

- **Why it slips through:** Renders identically in light mode on one viewport while breaking theme tokens, responsive breakpoints, and `@media print`.
- **Detection:** `rg "style=\{\{" frontend/src/` — flag static layout/color/border inline styles (dynamic runtime percentages like `style={{ width: `${pct}%` }}` are legitimate).
- **Remediation:** Move repeated or themed styling to `frontend/src/styles/app.css` using CSS variables (`var(--*)`) and existing layout utilities.

---

## SLOP-063 · Hardcoded Hex / RGB Colors & Undefined CSS Variables

Writes literal hex colors (`#333`, `#ef4444`, `#f3f4f6`) or invents non-existent CSS variables (`var(--border)`, `var(--radius)`) that silently fail to resolve instead of using Novel Engine's real tokens (`var(--line)`, `var(--radius-s)`, `var(--danger)`, `var(--accent)`).

```css
/* SLOP — --border and --radius do not exist in app.css! */
.panel {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  color: #4b5563;
}
```

```css
/* CLEAN — verified tokens defined in :root */
.panel {
  border: 1px solid var(--line);
  border-radius: var(--radius-s);
  color: var(--ink-soft);
}
```

- **Why it slips through:** CSS silently ignores unresolved `var(--typo)` declarations with zero build errors.
- **Detection:** Automated check comparing every `var(--foo)` reference in `frontend/src/` against `:root` definitions in `app.css`, plus scanning for raw hex colors in `.tsx`/`.css` outside `:root`.
- **Remediation:** Replace invented tokens and raw hex values with defined design tokens.

---

## SLOP-064 · Non-Semantic Clickables & Missing Keyboard/Focus Access

Attaches `onClick` to `<div>`, `<span>`, `<g>`, or `<li>` without semantic `<button>` / `<a>`, keyboard `Enter`/`Space` handling, `tabIndex`, or visible `:focus-visible` outlines.

```tsx
// SLOP — inaccessible to keyboard users and screen readers
<div className="card" onClick={() => selectPlace(place.key)}>
  {place.name}
</div>
```

```tsx
// CLEAN — native semantic button (or role="button" + tabIndex={0} + Enter/Space + focus ring for SVG)
<button type="button" className="card-btn" onClick={() => selectPlace(place.key)}>
  {place.name}
</button>
```

- **Why it slips through:** Mouse clicks in quick manual checks work fine.
- **Detection:** `rg "<(div|span|li|p)[^>]*onClick" frontend/src/`; `axe` (`expectAccessible`) checks in Vitest.
- **Remediation:** Always use `<button type="button">` for actions and `<Link>` / `<a>` for navigation; ensure SVG interactive targets carry `tabIndex={0}`, `role="button"`, `aria-label`, `onKeyDown`, and a visible focus ring.

---

## SLOP-065 · Missing Form Labels, Table Semantics & ARIA State

Renders bare `<input>` / `<select>` / `<textarea>` without `<label htmlFor>`, clickable toggle chips without `aria-pressed`, progress bars without `role="progressbar"` + `aria-valuenow`, or data tables without `<caption>` and `<th scope="col">`.

```tsx
// SLOP
<button className={active ? 'btn primary' : 'btn'} onClick={() => setFilter('tk')}>
  [TK] markers
</button>
<div className="bar"><div style={{ width: `${pct}%` }} /></div>
```

```tsx
// CLEAN
<button type="button" className={active ? 'btn primary' : 'btn'} aria-pressed={active} onClick={() => setFilter('tk')}>
  [TK] markers
</button>
<div className="bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Word share">
  <div style={{ width: `${pct}%` }} />
</div>
```

- **Why it slips through:** Visual users see the color change; assistive technology hears nothing.
- **Detection:** Audit `<button>` without `type=`, toggle buttons without `aria-pressed`, `<table>` without `<th scope="col">`, and run `expectAccessible(container)`.
- **Remediation:** Wire explicit ARIA state, semantic table markup, `type="button"`, and `useId()` for dynamic input/datalist associations.

---

## SLOP-066 · Raw Developer Jargon & Internal Identifiers Leaking Into User Copy

Displays raw enum values (`under_pressure`, `fictional_parallel`, `genre_fan`, `VIA_WEB`), technical jargon (`mutation_id`, `cypher`, `vector`, `UUID`, `endpoint`, `schema`), or raw singular/plural grammar (`1 scenes`, `1 beats`) directly in UI text.

```tsx
// SLOP
<Badge>{sample.register_tag}</Badge>         {/* renders "under_pressure" */}
<span>{scenes.length} scenes</span>          {/* renders "1 scenes" */}
<p>Payload sent to mutation endpoint.</p>    {/* leaks internal terms */}
```

```tsx
// CLEAN
<Badge>{registerLabel(sample.register_tag)}</Badge>  {/* renders "Under pressure" */}
<span>{plural(scenes.length, 'scene')}</span>        {/* renders "1 scene" */}
<p>Saved as a suggestion for review.</p>
```

- **Why it slips through:** Developers read enum keys effortlessly; authors see machine strings.
- **Detection:** Check `frontend/src/lib/vocabulary.ts` (`INTERNAL_TERMS`), grep for raw `_` snake_case strings rendered in JSX, and use `plural()` from `frontend/src/lib/words.ts`.
- **Remediation:** Map every enum to plain-language author labels and enforce pluralization helpers.

---

## SLOP-067 · Generic "AI Slop" Visual Clichés & Decorative Noise

Drops gratuitous emoji icons (`🚀`, `✨`, `🔥`) in production chrome, rainbow purple-pink gradients, fake glassmorphism, or placeholder marketing copy ("Supercharge your workflow with AI-powered magic!") that clashes with the product's deliberate visual language.

```tsx
// SLOP
<h2>✨ AI-Powered World Magic 🚀</h2>
<p className="hint">Seamlessly elevate your storytelling with cutting-edge intelligence.</p>
```

```tsx
// CLEAN — calm, editorial, author-focused copy matching Novel Engine's design system
<h2>World research</h2>
<p className="hint">Gather real-world geography and history, then review suggestions before adding them to your story.</p>
```

- **Why it slips through:** Looks "polished" in a screenshot while eroding product craft and voice.
- **Detection:** Scan UI TSX and user-facing strings for gratuitous emoji, purple-gradient inline styles, and cliché marketing filler.
- **Remediation:** Match Novel Engine's calm editorial voice and existing icon set (`frontend/src/components/icons.tsx`).
