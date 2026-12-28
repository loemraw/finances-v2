# Design Direction

Visual principles, layout intent, and theming conventions for `finances-v2`. Exact palette values, CSS custom properties, and component selectors live in code as the single source of truth (`frontend/src/lib/design/` and `frontend/src/lib/ui/`).

## Visual Philosophy

A **warm paper + crisp ink** hybrid inspired by **Hacker News** (compact scannable chrome, high information density, low visual noise) and **GOV.UK** (flat structural clarity, accessibility-first typography, unmistakable focus states).

- **Zero animations or transitions:** Instant, deterministic state changes (`transition: none`, no `@keyframes`).
- **Zero drop shadows:** Flat surfaces separated by `1px` hairlines and `2px`–`3px` structural/active rules.
- **Sharp utilitarian corners:** Square panels/notices (`0px`) and barely softened controls (`2px`).
- **GOV.UK-style focus indicator:** High-contrast black-on-yellow fill with a solid `2px` outline on keyboard `:focus-visible`, clearly visible in both light and dark modes. The text editor gets a yellow frame instead of the fill, on which its colors would be lost.
- **System typography only:** Native sans-serif for UI/prose and native monospace with `tabular-nums` for figures and for text from the books' files. Zero external webfonts or icon packs.
- **WCAG AA contrast everywhere:** Every text/surface pair meets `>= 4.5:1` (`>= 3:1` large text) in both light ("Warm Paper") and dark ("Warm Charcoal") palettes.

## Layout & Navigation

- **Desktop (`>= 768px`, the top bar `>= 880px`):** Compact single-row monochrome top bar (brand + primary nav left, quiet theme toggle + utility links right) over a centered max-width content container with flush outer gridlines. Active routes use bold ink and a solid bottom bar anchored to the topbar hairline.
- **Mobile (`< 768px`):** Top bar collapses to brand + bordered `Menu` button opening a flat stacked drawer. It does so below `880px` already, because its links need that much. All interactive touch targets stay `>= 44×44px` with zero horizontal overflow.
- **Buttons and links:** Buttons are always boxed, and underlined text is always a link. There are no exceptions, not even for small actions such as "Delete".
- **Budgets:** Going over a target looks like anything else: words such as "$60.00 over", and no red or warning.
- **Tables:** Full columns on desktop. On mobile each row folds into two lines, with secondary columns under the name, instead of scrolling sideways (`data-fold` in `Table.svelte`). Rows with a picker, as on Transactions, take a third line for it, and a fourth if there are two buttons. From `768px` on, Transactions has sticky column headings. Each part of a split gets a line of its own, with one Details button for the whole transaction.
- **hledger's messages and text from the books:** Never wrapped, because messages mark places in the lines above, and an amount belongs next to its account. The block scrolls sideways by itself, also with the keyboard, and a rule at its right edge says that there's more (`CodeBlock.svelte`, and `Reason.svelte` for every error).
- **Text someone edits:** hledger text has an editor (`TextEditor.svelte`), in which each part of a line has a color of its own. The colors carry no meaning. What a line means is said by a quiet label at its end, or below it on a phone, in the words of the rest of the app. A label is hidden from the moment that it may be wrong until it's right again, and it keeps its place, so that nothing moves. Labels of lines that nobody touched stay, without an amount that depends on the other lines. Once a message says what's wrong, the empty places close, because they'd look like empty lines. On a phone, a label starts where its account starts, with more space after it than before. A line that doesn't fit goes on below, further in, and an amount stays together with its asset. What only the app needs, such as a transaction's id, isn't shown and can't be typed into, but it's saved with the rest. A double click takes a whole name, or a number without its sign and its asset, and a triple click takes a line without its break.
- **Suggestions while typing:** What Enter would take is marked in the list. Nothing is marked where something new is as likely as something known, such as a payee, so Enter keeps what was typed. Something that would be added to the books is never marked by itself. On a line that "Add a split" made, categories come first. Choosing a whole account shows all of them, with the present one marked. The list stays within the editor's width, ends with a whole entry, and opens below the line if at least a few entries fit there.
- **What's wrong with a text:** A sentence or two says what's wrong and what to do, and never what a program printed. The line it's about has a wavy underline, because a straight one is a link. Both wait until someone has stopped typing, and until they've left an empty line that they're on. If there's one thing to do about it, a button next to it does that. When labels and buttons are off, it says why.
- **What isn't saved yet:** What someone typed stays when they close a row or go to another page. The closed row says "Not saved". Where it's opened again, a notice says "This isn't saved yet", with "Start over". "Cancel" drops it. If its transaction is gone, the notice for changes that weren't saved says so and shows what was typed until it's dismissed. Text never vanishes without a word.
- **One choice at a time:** "It's a move" first shows what could be the other half, and suggests accounts only once someone asks for another one. Both at once would cover each other, and on a phone so would the keyboard. A question such as "Join these two into one move?" takes the place of the form's buttons until it's answered.
- **Drawings** (the line on What changed, the diagram on Cash flow): d3 works out where things go, and the SVG is our own, with links that are real links. Ink for what's there and the accent for what's picked out, never a color per category. Thin flows have more of it than wide ones, so that they can be seen as well. An amount is always there: if there isn't room, the name gets shorter. The Cash flow diagram has the same figures in a table under it. What changed has a single focus stop on the chart. The arrow keys inspect a date and closing value, Enter opens its report, and the date fields let people choose a range. On a phone, the diagram of Cash flow isn't shown, because four columns leave no room for names.
- **A day** is chosen with `DayField`, which takes what's typed only on Enter or on leaving.
- **What was saved:** Transactions and Budgets say so at the bottom of the window, so that it's seen anywhere in a long list and moves no row (`SaveOutcome.svelte`).
- **Skip link:** First focusable control jumps to `<main id="main-content">`, rendering as a full-width top focus bar above the header when focused. Programmatic `tabindex="-1"` landmark targets suppress click outlines.

## Theming & Customization Conventions

Code is the source of truth:

- **Tokens & themes:** `frontend/src/lib/design/tokens.css` (declares `@layer tokens, reset, base, components, patterns;`, two-tier semantic + component custom properties, and light/dark palettes via `prefers-color-scheme` and `[data-theme]`).
- **Base & component styles:** `frontend/src/lib/design/patterns.css` (all rules layered, consuming custom properties only).
- **Theme state & no-flash boot:** `frontend/src/lib/design/theme.svelte.ts` (`System → Light → Dark` cycle persisted in `localStorage`) and the pre-paint `<head>` script in `frontend/src/app.html`.
- **Custom overrides:** `frontend/src/lib/design/custom.css` (unlayered, imported last in `frontend/src/routes/+layout.svelte` so overrides win without `!important`; see its header comment for safe light/dark override patterns).
- **Shared primitives:** `frontend/src/lib/ui/` (exported via `index.ts`).

Rules for adding or changing UI primitives:

1. Keep base component styling in `patterns.css` inside `@layer components`—do not use Svelte scoped `<style>` blocks, so custom CSS never fights hashed selectors.
2. Label every component and sub-part with stable semantic `.ui-*` classes and `data-ui` / `data-*` state attributes, and accept an optional `class` prop.
3. Reference CSS custom properties only; never hardcode hex colors outside `src/lib/design/` or use inline `style=` attributes (enforced by `frontend/eslint.config.js` and `tests/unit/test_layering.py`).
4. CodeMirror brings a stylesheet of its own, outside of every layer, which `patterns.css` can't override. What has to differ from it is in the `LOOK` of `src/lib/ui/editor.ts`, with custom properties only. The rest of the editor's look is in `patterns.css` like everything else.
5. Controls are the browser's own, so that native and non-native looks don't mix. Lists of choices use its picker through `SelectField` (with `onchoose` if a choice saves at once, so that going through them with the keyboard saves nothing), never a `datalist` or a custom list. Groups in a list are its `optgroup`s. A form choice between two or three things uses `RadioField`, and a bar uses `ProgressBar`. The Prices table uses adjacent boxed buttons to switch its layout in place. The text editor shows its own suggestions while someone types.
