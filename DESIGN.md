# Design Direction & Theming Architecture

Authoritative visual language, accessibility contract, token architecture, and UI primitive catalog for `finances-v2`.

## 1. Visual Philosophy

`finances-v2` follows a **warm paper + crisp ink** hybrid inspired by **Hacker News** (high information density, compact scannable chrome, clear hierarchy) and **GOV.UK** (structural clarity, unambiguous focus indicators, accessibility-first typography and spacing).

### Hard Visual Rules

- **Zero animations or transitions:** No `transition`, no `@keyframes`, no CSS motion. State changes are instantaneous and deterministic.
- **Zero drop shadows:** No `box-shadow` elevation. Surfaces are flat and separated by crisp `1px` hairlines (`--color-border`) or `2px` structural rules (`--color-border-strong`).
- **Sharp utilitarian corners:** Radii are strictly `0px` (`--radius-none`) for surfaces/notices and `2px` (`--radius-sm`) for buttons/controls.
- **Unmistakable GOV.UK-style focus indicator:** Interactive controls receive a high-contrast `#ffdd00` background (`--color-focus-bg`), `#0b0c0c` foreground ink (`--color-focus-ink`), and a crisp `2px` solid `#0b0c0c` outline in both light and dark modes.
- **System typography only:** Zero external font downloads. UI text uses the native system sans-serif stack at `15px` (`0.9375rem`) base size with `1.5` line-height. Figures, IDs, and ledger commit numbers use the native system monospace stack with `font-variant-numeric: tabular-nums`.
- **WCAG AA contrast everywhere:** Every foreground/background pair meets `>= 4.5:1` for normal text and `>= 3:1` for large text, including muted text, subtle secondary surfaces, notices, links, and buttons in both light and dark modes.

---

## 2. Color Palettes

### Light Mode — "Warm Paper" (Default on `:root`, `color-scheme: light`)

| Token | Value | Purpose |
| --- | --- | --- |
| `--color-bg` | `#f6f6ef` | Page canvas |
| `--color-surface` | `#ffffff` | Primary content panels and controls |
| `--color-surface-subtle` | `#ecebe2` | Topbar, notices, subtle hover/disabled surfaces |
| `--color-ink` | `#0b0c0c` | Primary text |
| `--color-ink-muted` | `#4a5358` | Secondary text, leads, key-value terms |
| `--color-border` | `#d0cfc5` | Standard `1px` structural hairlines |
| `--color-border-strong` | `#0b0c0c` | Strong `2px` topbar/active rules and button borders |
| `--color-accent` | `#145a96` | Links, status bar, primary buttons |
| `--color-accent-hover` | `#003078` | Link and primary button hover |
| `--color-accent-ink` | `#ffffff` | Text on `--color-accent` surfaces |
| `--color-focus-bg` | `#ffdd00` | Focus fill |
| `--color-focus-ink` | `#0b0c0c` | Focus text and outline |
| `--color-positive` | `#006837` | Positive financial deltas and confirmation accents |
| `--color-danger` | `#b12a17` | Error notice bar and destructive accents |
| `--color-warning` | `#7a4900` | Warning accents |

### Dark Mode — "Warm Charcoal" (`color-scheme: dark`)

Applied automatically via `@media (prefers-color-scheme: dark)` when `data-theme` is not `'light'`, and explicitly via `:root[data-theme='dark']`:

| Token | Value | Purpose |
| --- | --- | --- |
| `--color-bg` | `#141413` | Page canvas |
| `--color-surface` | `#1c1c1a` | Primary content panels and controls |
| `--color-surface-subtle` | `#262623` | Topbar, notices, subtle hover/disabled surfaces |
| `--color-ink` | `#f2f2ec` | Primary text |
| `--color-ink-muted` | `#a8a89f` | Secondary text, leads, key-value terms |
| `--color-border` | `#3a3a35` | Standard `1px` structural hairlines |
| `--color-border-strong` | `#f2f2ec` | Strong `2px` topbar/active rules and button borders |
| `--color-accent` | `#7cc0ff` | Links, status bar, primary buttons |
| `--color-accent-hover` | `#aad6ff` | Link and primary button hover |
| `--color-accent-ink` | `#0b0c0c` | Text on `--color-accent` surfaces |
| `--color-focus-bg` | `#ffdd00` | Focus fill |
| `--color-focus-ink` | `#0b0c0c` | Focus text and outline |
| `--color-positive` | `#5fd38d` | Positive financial deltas and confirmation accents |
| `--color-danger` | `#ff8a80` | Error notice bar and destructive accents |
| `--color-warning` | `#f2be5c` | Warning accents |

---

## 3. Theme Switching & No-Flash Boot

- Managed by `frontend/src/lib/design/theme.svelte.ts`.
- Modes cycle in deterministic order: `system -> light -> dark -> system`.
- Persisted under `localStorage` key `finances-theme` inside `try/catch`; missing or invalid values fall back to `'system'`.
- DOM attribute contract on `<html>`:
  - `'light'` sets `data-theme="light"`
  - `'dark'` sets `data-theme="dark"`
  - `'system'` removes `data-theme` so OS `prefers-color-scheme` controls the palette
- A tiny synchronous inline script in `frontend/src/app.html` `<head>` applies `data-theme` before first paint so reloads never flash the wrong theme.

---

## 4. Customizable & Themable CSS Architecture

The stylesheet architecture is designed so the owner can re-theme the entire app or restyle individual components without fighting Svelte scoped hashes or writing `!important`.

### Cascade Layers

`frontend/src/lib/design/tokens.css` declares the global layer order at line 1:

```css
@layer tokens, reset, base, components, patterns;
```

`frontend/src/routes/+layout.svelte` imports stylesheets once in strict order:

1. `$lib/design/tokens.css` — `@layer tokens` (Tier 1 semantic tokens + Tier 2 component tokens + dark mode overrides)
2. `$lib/design/patterns.css` — `@layer reset`, `@layer base`, `@layer components`, `@layer patterns`
3. `$lib/design/custom.css` — **unlayered** user override stylesheet (always wins over layered defaults without `!important`)

Shared UI primitives in `frontend/src/lib/ui/` do **not** use Svelte scoped `<style>` blocks for base component styling, ensuring predictable, flat selectors in `patterns.css`.

### Two-Tier Token Reference

#### Tier 1 — Semantic Theme Tokens

- **Colors:** `--color-bg`, `--color-surface`, `--color-surface-subtle`, `--color-ink`, `--color-ink-muted`, `--color-border`, `--color-border-strong`, `--color-accent`, `--color-accent-hover`, `--color-accent-ink`, `--color-focus-bg`, `--color-focus-ink`, `--color-positive`, `--color-danger`, `--color-warning`
- **Typography:** `--font-sans`, `--font-mono`, `--text-xs` (`0.8125rem`), `--text-sm` (`0.875rem`), `--text-base` (`0.9375rem` / `15px`), `--text-lg` (`1.125rem`), `--text-xl` (`1.5rem`), `--text-2xl` (`1.75rem`), `--leading-tight` (`1.25`), `--leading-base` (`1.5`), `--leading-relaxed` (`1.6`), `--font-weight-regular` (`400`), `--font-weight-medium` (`500`), `--font-weight-semibold` (`600`), `--font-weight-bold` (`700`)
- **Spacing:** `--space-1` (`0.25rem`), `--space-2` (`0.5rem`), `--space-3` (`0.75rem`), `--space-4` (`1rem`), `--space-5` (`1.25rem`), `--space-6` (`1.5rem`), `--space-8` (`2rem`), `--space-10` (`2.5rem`)
- **Radii:** `--radius-none` (`0px`), `--radius-sm` (`2px`)
- **Borders:** `--border-thin` (`1px`), `--border-strong` (`2px`), `--border-active` (`3px`), `--border-accent-bar` (`4px`)
- **Layout:** `--layout-max-width` (`1200px`), `--layout-gutter` (`var(--space-4)`), `--layout-gutter-desktop` (`var(--space-6)`), `--layout-touch-min` (`44px`)

#### Tier 2 — Component Tokens

Every component token defaults to a semantic token so overriding a semantic token re-themes the entire app while overriding a component token tunes a single primitive:

- **Topbar:** `--topbar-bg`, `--topbar-ink`, `--topbar-border-color`, `--topbar-border-width`, `--topbar-mobile-border-strong`, `--topbar-link-ink`, `--topbar-link-active-border`, `--topbar-mobile-bg`, `--topbar-mobile-border`
- **Button:** `--button-bg`, `--button-bg-hover`, `--button-ink`, `--button-border-color`, `--button-primary-bg`, `--button-primary-bg-hover`, `--button-primary-ink`, `--button-primary-border-color`, `--button-disabled-bg`, `--button-disabled-ink`, `--button-disabled-border-color`, `--button-radius`, `--button-padding-y`, `--button-padding-x`
- **Notice:** `--notice-bg`, `--notice-ink`, `--notice-border-color`, `--notice-accent-color`, `--notice-status-accent`, `--notice-error-accent`, `--notice-bar-width`, `--notice-padding-y`, `--notice-padding-x`, `--notice-radius`
- **Page Header:** `--page-header-title-size`, `--page-header-title-ink`, `--page-header-lead-ink`, `--page-header-border-color`, `--page-header-gap`
- **Key-Value List:** `--kv-term-ink`, `--kv-value-ink`, `--kv-border-color`, `--kv-padding-y`, `--kv-term-width`
- **Surface:** `--surface-bg`, `--surface-ink`, `--surface-border-color`, `--surface-padding`, `--surface-radius`

---

## 5. Responsive Layout & Navigation Shell

- **Centered content container:** `max-width: var(--layout-max-width)` (`1200px`) with `1rem` horizontal gutters on mobile and `1.5rem` on desktop (`>= 768px`).
- **Desktop (`>= 768px`):** Compact single-row `<header class="ui-topbar">` with a `1px` bottom hairline, monochrome topbar chrome, brand link (`finances-v2`) flush with the left content gridline + primary navigation (`Transactions`, `Budgets`), and utility group (quiet `ThemeToggle`, `Settings` flush with the right content gridline). The mobile `Menu` toggle is hidden.
- **Mobile (`< 768px`, verified at `390×844`):** Inline desktop navigation and desktop utility group are hidden (`display: none`). The topbar renders `finances-v2` flush on the left and a bordered `Menu` button (`>= 44×44px`, inverted ink/surface when `aria-expanded="true"`) on the right. Opening `Menu` mounts `#mobile-nav-panel` with full-width `>= 44px` stacked links (`Transactions`, `Budgets`, `Settings`), a quiet centered full-width `ThemeToggle`, and a `2px` strong bottom border at the foot of the header. Clicking a link, navigating to another route, or pressing `Escape` closes the panel (`Escape` restores focus to `Menu`).
- **Active routes:** Active links carry `aria-current="page"`, `data-active="true"`, bold ink, and a solid active indicator anchored flush across the desktop topbar hairline (`3px` bottom bar) or on mobile (`--color-surface` row with `4px` left bar and `2px` bottom rule).
- **Skip link:** First focusable control is `<a href="#main-content" class="ui-skip-link"><span class="ui-skip-link__inner">Skip to main content</span></a>`, visually hidden with `opacity: 0; pointer-events: none` until focused, then rendered as a full-width GOV.UK-style top bar above `<header class="ui-topbar">` aligned with the page container.

---

## 6. Component Selector Catalog (`.ui-*` and `data-ui`)

Every canonical primitive in `frontend/src/lib/ui/` accepts an optional `class` prop, uses zero inline `style=` attributes, and exposes stable `.ui-*` classes plus `data-ui` attributes:

| Primitive | Root Class | `data-ui` | Data Attributes | Key Sub-Parts |
| --- | --- | --- | --- | --- |
| `AppShell` | `.ui-app-shell` | `app-shell` | — | `.ui-skip-link` (`skip-link`), `.ui-skip-link__inner`, `.ui-topbar` (`topbar`), `.ui-topbar__inner` (`topbar-inner`), `.ui-topbar__left` (`topbar-left`), `.ui-topbar__brand` (`brand-link`), `.ui-topbar__nav` (`primary-nav`), `.ui-topbar__link` (`nav-link`, `data-active`), `.ui-topbar__utils` (`utility-nav`), `.ui-topbar__menu-button` (`menu-toggle`, `data-state`), `.ui-topbar__mobile-panel` (`mobile-menu`, `data-state="open"`), `.ui-topbar__mobile-nav` (`mobile-nav`), `.ui-topbar__mobile-link` (`mobile-nav-link`, `data-active`), `.ui-topbar__mobile-utils` (`mobile-utility-nav`), `.ui-topbar__mobile-theme-toggle`, `.ui-main` (`main`), `.ui-container` (`container`) |
| `ThemeToggle` | `.ui-theme-toggle` | `theme-toggle` | `data-theme-mode="system\|light\|dark"` | — |
| `Button` | `.ui-button` | `button` | `data-variant="secondary\|primary"` | `.ui-button--secondary`, `.ui-button--primary` |
| `PageHeader` | `.ui-page-header` | `page-header` | — | `.ui-page-header__body` (`page-header-body`), `.ui-page-header__title` (`page-header-title`), `.ui-page-header__lead` (`page-header-lead`), `.ui-page-header__actions` (`page-header-actions`) |
| `Notice` | `.ui-notice` | `notice` | `data-tone="neutral\|status\|error"` | `.ui-notice--neutral`, `.ui-notice--status`, `.ui-notice--error` |
| `KeyValueList` | `.ui-kv-list` | `kv-list` | — | `.ui-kv-list__row` (`kv-row`), `.ui-kv-list__term` (`kv-term`), `.ui-kv-list__value` (`kv-value`, `data-mono="true"`), `.ui-kv-list__value--mono` |
| Surface pattern | `.ui-surface` | `surface` | — | Structural panel container; pairs with `.ui-stack` and `.ui-inline-link` |

---

## 7. Custom Theme Override Example

Edit `frontend/src/lib/design/custom.css` (unlayered, loaded last in `+layout.svelte`) to swap tokens or target any `.ui-*` selector cleanly without `!important`.

**Important cascade note for color tokens:** Because unlayered CSS always wins over `@layer tokens`, overriding a color token on an unlayered `:root` alone would also beat the layered dark-mode rules in `tokens.css` (leaving dark-mode ink on a light background). Use one of these safe patterns:

```css
/* Pattern A: Override light AND dark color tokens together (unlayered) */
:root {
	--color-bg: #faf8f2;
	--color-accent: #0f4c5c;
	--color-accent-hover: #09303b;
}

@media (prefers-color-scheme: dark) {
	:root:not([data-theme='light']) {
		--color-bg: #121413;
		--color-accent: #7fd4e6;
		--color-accent-hover: #a8e4f0;
	}
}

:root[data-theme='dark'] {
	--color-bg: #121413;
	--color-accent: #7fd4e6;
	--color-accent-hover: #a8e4f0;
}

/* Pattern B: Override light-only colors inside @layer tokens so built-in dark mode still applies */
@layer tokens {
	:root {
		--color-bg: #faf8f2;
		--topbar-bg: #e8e5d8;
	}
}

/* Non-color structural tokens can be overridden directly on unlayered :root */
:root {
	--button-radius: 0px;
}

/* Target a stable component selector directly */
.ui-notice[data-tone='error'] {
	font-weight: var(--font-weight-semibold);
}
```

---

## 8. Boundaries & Enforcement

- **Tokens & CSS:** `frontend/src/lib/design/` (`tokens.css`, `patterns.css`, `custom.css`, `theme.svelte.ts`).
- **Shared primitives:** `frontend/src/lib/ui/` exported via `frontend/src/lib/ui/index.ts`.
- **Mechanical guardrails:** `frontend/eslint.config.js` and `tests/unit/test_layering.py` prohibit route files from importing `$lib/design/*.css` (except `+layout.svelte`), importing headless UI libraries directly, using raw hex color literals outside `src/lib/design/`, or using inline `style=` attributes.
