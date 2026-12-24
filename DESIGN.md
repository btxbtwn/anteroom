# Anteroom design rules

Visual and interaction rules for Anteroom's web UI, keeping every screen
consistent with Settings and the chat composer (drawn from Linear, Vercel, and
Stripe; sources below). When a rule here and a screen disagree, fix the screen
in the same PR or file a follow-up.

## Principles

1. **Neutral by default.** Text, borders, surfaces and the primary action are
   gray or ink. Color means a status the seller should notice. The primary
   button is the darkest element (light) or lightest (dark), never brand blue.
   Marketplace brand colors appear in their logos only.
2. **One of everything.** One page layout, one tab style, one card surface, one
   type scale. Reuse shared components before writing new markup.
3. **Content first, chrome quiet.** Navigation, labels and helper text sit
   behind seller data. Every border, badge or animation must orient the seller,
   show state, or guide action — delete anything purely decorative.
4. **Say less, in the seller's words.** Delete any text the seller can act
   without. Keep page descriptions to one sentence; put secondary explanations
   in tooltips, not sublabels or walls of text. Show each fact once per page
   and use one term per concept everywhere. Write plain, literal copy — no
   slogans, cute headings, "X, not Y" phrasing, or backend/enum leaks. Name
   every button after its exact action ("Create rule", not "Submit"). Avoid
   joining words with `·` or `|` separators; use layout instead. Switch
   relative timestamps to an absolute date after 7 days, and always pluralize
   counts properly (never `1 items`).

## Use these, not new markup

| Need | Use |
|---|---|
| Workspace page | `WorkspacePage` (`src/components/WorkspacePage.tsx`) |
| Page title, one-line description, actions on the right | `PageHeader` |
| Section with a title and optional actions | `PageSection` |
| Grouped surface with hairline dividers | `Panel`, `RowList`, `ListRow` |
| Labelled form control | `FormField` (label above, 12px medium, muted) |
| Empty list | `EmptyRow`, or `Empty` from `ui/empty` for a whole page |
| Loading page | `PageSkeleton` (never a bare "Loading…" line for a page) |
| Errors | `PageError`, `FormError` |
| Page-level tabs | `WorkspaceTabs` with `main` |
| A choice between two to four views inside a panel | `ToggleGroup` (segmented) or `WorkspaceTabs` without `main` |
| Buttons, inputs, selects, checkboxes, switches, badges | `src/components/ui/*` |
| Settings-style rows | the components in `components/settings/` |

Do not use a raw `<select>` or `<input type="checkbox">` in new code. Use
`Select`, `Checkbox` and `RadioGroup`. The one exception is `NativeSelect` in
`ListingFormControls.tsx`: marketplace form fields with long option lists use it
so phones show their own picker and keyboard. Use it only for that.

## Tokens

Use the theme variables and Tailwind classes from `styles/t3-theme.css`. Never
hard-code a hex or `rgb()` color in a component or legacy stylesheet. The one
exception is drawing over live third-party content (the browser preview).

**Text color**
- `text-foreground`: primary text and figures.
- `text-muted-foreground`: secondary text, labels and descriptions.
- Status: `text-success-foreground`, `text-warning-foreground`,
  `text-destructive-foreground`, `text-info-foreground`. Use them only for a
  state that needs attention. A routine state (*Draft*, *Active*, *Sold*) is a
  muted word with a 6px colored dot (`ListingStatusLabel`), not colored text.
- Primary action and focus: `bg-primary` is ink (zinc-900 / neutral-100) and
  the focus ring is gray. Do not reintroduce a blue accent for buttons,
  switches, charts or selection.

**Surfaces**
- Page: `bg-background`.
- Card or panel: `rounded-xl border border-border/60 bg-card/40`. In dark mode
  depth comes from a slightly lighter surface and a soft border, not from
  shadows or glows.
- Hover and selected rows: `bg-accent`. Do not mark selection with a colored
  stripe on one edge.

**Type scale.** Pick from this list; do not invent sizes.

| Use | Size | Weight |
|---|---|---|
| Page title (`PageHeader`) | 20px (`text-xl`) | 600, `tracking-tight` |
| Large figure in a metric card | 24px | 600, `-0.02em` |
| Dialog title, phone page title | 16–17px | 600 |
| Listing row title in the sidebar | 16px (`text-base`) | 500 |
| Section title, row title, body | 14px (`text-sm`) | 500 for titles, 400 for body |
| Labels, descriptions, metadata | 12px (`text-xs`) | 500 for labels, 400 otherwise |
| Dense metadata, IDs, counters | 11px (`text-2xs`) | 400 |

- Weights are 400, 500 and 600 only. No 700 or 800 in app UI. Never change
  font weight on selection or hover (it causes layout shift).
- No uppercase or letter-spaced "eyebrow" labels above headings. Labels are
  sentence case.
- Figures, prices and counts use `tabular-nums`. Use `font-mono` only for
  literal machine text (order IDs, SKUs, code, commands) at `text-2xs`, muted;
  dropdown and menu options always use the body font.
- Tighten letter-spacing only at 20px and above.

**Spacing.** Multiples of 4px: 4, 8, 12, 16, 20, 24, 32, 48. Inside a panel, 16px
padding (12px on phones). Between page sections, 24–32px. Apply proximity: keep
related items close together, use larger gaps between groups for visual breaks,
and give every heading more space above it than below it so it binds to the
section it introduces. Put each control next to the thing it changes, align
items cleanly, and give sibling controls the same size.

**Radius.** Controls `rounded-lg` (10px); cards and panels `rounded-xl` (14px);
dialogs as `ui/dialog` sets them. An inner radius is never larger than its
container's.

**Browser surfaces.** Style text selection, caret, scrollbars, focus rings, and
link underline offsets from `styles/t3-theme.css` tokens rather than raw browser
defaults.

## Patterns

**Page header.** Title, at most one sentence of description, actions on the
right with at most one filled primary button per view. Give each view one
dominant element so the page stays simple without feeling bland. The breadcrumb
already names the page; do not repeat it in a second large heading below. If a
page has no visible title, keep an `sr-only` `<h1>`.

**Page width.** Every page uses one of two widths from `PAGE_WIDTH` in
`WorkspacePage.tsx`. `readable` (896px, the default) is for forms, settings
and lists read top to bottom: Today, Settings, Automations. `expanded`
(1280px) is only for pages built around a table, calendar or chart:
Analytics and the inventory table. Do not add a third width or a page-local
`max-w-*`. Inside the container, use the available width before wrapping or
truncating, and do not add extra max-width caps to text. Keep the main content
above the fold on a 14-inch laptop, and check narrow widths.

**Navigation.** Every page link has a visible name or, where space forces an
icon, a tooltip with its name. On desktop the pages sit in the navigation rail
on the left edge: icons at rest, names once a mouse rests on it (about 200 ms)
or the keyboard reaches it, and always while it is pinned (`[`), when the page
moves over to make room. Phones use the navigation drawer.

**Tabs.** Page tabs are muted labels with a 2px foreground underline on the
active one (`.page-tabs`). No brand-colored or tinted tabs, no bordered
buttons pretending to be tabs. One tab style per level of navigation across
the whole app.

**Badges and telemetry.** Reserve badges for exceptional, dynamic or non-default
states (*Paused*, *Needs review*, *Disconnected*, *Revoked*, *Failed*). Do not
display a perpetual badge (*Active*, *Connected*, *Live*, *Synced*, *Verified*)
on normal default items, and hide zero-count badges when nothing needs
attention. Never animate or pulse a badge or status dot unless it represents an
active in-flight process.

**Metrics and charts.** Label (12px, muted), figure (24px), optional one-line
footnote. Delete low-value data (unnecessary counts, timestamps, KPI tiles,
share bars) unless the seller can act on it. An unknown value keeps its words
("Not available", "—") but renders at body size in muted color (`MetricValue`),
so it never looks like data. Never show `$0.00` for something that was not
recorded. Draw charts with straight lines and square marks, and always show
isolated points.

**Lists.** One `Panel` with dividers, not a stack of separate cards. Title on
the left, the figure right-aligned, actions at the end of the row. Make the full
row clickable, with a cue visible before hover. Show a summary first, and cap
long lists with "Show more". Show logos instead of words whenever possible for
brands and integrations (`MarketplaceLogo`, `providerIcons`). Do not nest cards
inside cards (`Panel` inside `Panel`, `RowList` inside `Panel`, or bordered
sub-cards inside a `SettingsRow`); separate groups inside a panel with spacing
and hairline dividers.

**Forms.** One label above every control — do not add a sublabel except to
display an error message; put optional guidance in a tooltip instead. Group
related checkboxes under a `legend` ("Actions", "Marketplaces"). Placeholders
show an example or the empty meaning ("Any", "All matching items"), never a
value that looks filled in. Show proper names (`marketplaceName("ebay")` is
"eBay"), never internal ids or raw enum strings. Keep a disabled button's label
as its action ("Save offer settings"), not an instruction or status sentence
("Select items to import"); explain why it is disabled beside it when needed.
Put an error next to its field.

**Loading and empty states.** Use one skeleton that matches the shape of the
final layout; never chain skeletons or flash an empty state while loading. When
filtering, sorting, or paginating, keep previous rows rendered with a quiet
in-place indicator instead of collapsing the list to a spinner. Hide a section
that does not apply; show an empty state with a CTA only when the seller can add
the missing data, stating what is missing and what to do next in one line.

**Dialogs.** Never nest modals. If a flow needs a second step or detail view,
use an inline section, drawer, or navigation instead.

## How the interface behaves

The rules above cover how Anteroom looks. These cover how it responds. They
follow Nielsen's usability heuristics, NN/g's research on response times and
progress, Material 3, Apple's HIG, Polaris and WCAG 2.2 (sources at the end),
and the responsiveness targets in `AGENTS.md`.

**Acknowledge every input at once.** A tap, click or keystroke changes
something on screen within 100ms: the button presses, the row shows its new
state, the text appears. Save edits optimistically and show "Saving…" quietly
only when it takes longer than a second. Never freeze the page while the
server answers.

**Always show what is happening.** Any wait longer than a second gets a
status in place, on the thing it is about: the marketplace row says
"Listing…", not a spinner in a corner. Under 10 seconds, an indeterminate
spinner and the step's name are enough. Longer work shows the current step
("Uploading photos", "Saving the listing") or a count ("3 of 8"). Use a
determinate progress bar only when the number is real.

**Streaming replies.** Render finished blocks as markdown and stream the active
block word-by-word with open bold/italic/code closed (tables appear whole). Pace
reveals smoothly to match arrival, fading in new words once (no pacing/fade
under reduced motion); show the saved reply whole when done. Mark the end with a
caret that blinks only when motion is allowed. Stop replaces Send (Esc does the
same) and keeps written text. Auto-scroll only while at the bottom; scrolling up
shows **Scroll to end**. Announce completion once to screen readers (one haptic
on iPhone), never per word.

**Chat layout.** On phones, set replies at 16px (code 14px). The composer rests
at one line (44px touch target) and grows with input; messages and composer
share left/right edges at every width. Tables copy as spreadsheet cells.

**Busy is a state, not an error.** When work must wait (a busy marketplace or
rate-limited provider), accept it, show *Waiting* with reason ("Waiting for
Depop (1 ahead)") and **Cancel**, and start it on its turn — never refuse with
a red error. Waiting work stays scoped to the page unless saved, and marketplace
actions still require explicit confirmation (`AGENTS.md`).

**Keep the seller moving.** Long work never blocks navigation, typing or other
drafts. Surface running/waiting work in both the global activity tray and on the
item itself.

**Prevent errors before reporting them.** Disable or hide impossible actions and
explain why beside them ("Add a price to list on Mercari"). Validate on blur,
not every keystroke, and preserve typed input on failure.

**Write errors the seller can act on.** Name what failed (including the
marketplace/provider) and the next step in the seller's words ("Depop didn't
accept the size. Pick one from Depop's list."). No error codes, stack traces or
bare "Something went wrong". Place errors next to their target; use page-level
errors only for full-page failures.

**Undo over confirm, except where it reaches outside.** In-app changes (archive,
delete draft, remove photo) apply immediately with **Undo** in a toast. Confirm
only irreversible or external actions (publishing, delisting, sending offers),
naming what happens and where ("List on eBay and Depop"), with an action button
label — never "OK".

**Toasts are for news, not decisions.** Use toasts for off-screen updates (~5s,
longer with an action, max one action). Put decisions and careful reading in
place.

**Remember where the seller was.** Keep tabs and filters in the URL so views
are shareable and survive refresh. Restoring back navigation preserves scroll,
filters, search, selection, and in-progress edits.

**No layout shift.** Reserve space for loading, hover, and selected states.
Apply shared component changes across all sibling pages and remove obsolete
plumbing when deleting UI.

**Reachable by everyone.** Full keyboard support with visible focus rings. Touch
targets ≥ 24×24px (WCAG 2.2 AA) and 44px on phones (HIG). Announce in-place
status changes via live regions, and never rely on color alone.

## What generated UI tends to get wrong

Reject any change that adds:

- Purple/indigo/blue gradients, glows, aurora/blurred color backdrops, or
  colored/floating button or input shadows.
- Saturated blue/purple primary buttons, switches, or chrome accents (tab
  underlines, top/side stripes, tinted sections).
- Pulsing dots or perpetual badges (*Active*, *Connected*, *Live*, *Synced*,
  *Verified*) on normal static states.
- Pill clouds for suggestions (use a plain divided list), cards inside cards,
  or "fingernail" notch tabs.
- Uppercase/monospace "eyebrow" labels (`01 // OVERVIEW`), zero-padded numbers,
  or 28px+ / 700+ weight headings.
- Backend/enum leakage (`needs_review`, `thread`), hype verbs (*elevate,
  supercharge, unleash, streamline, empower, unlock, transform*), `"X, not Y"`
  copy, generic `"Submit"`/`"OK"` buttons, `·`/`|` text separators, or redundant
  heading/subheading/paragraph trios.
- Stacked input sublabels (use tooltips for secondary context), helper copy over
  two lines, nested modals, chained skeletons, or font-weight shifts on select.
- Second-order "tasteful AI" templates (oatmeal/cream surfaces, editorial serifs
  with mono tags, terracotta/sage accents).
- UI emoji or `SparklesIcon` (`IconSparkles`) — use action-specific 16px
  `lucide-react` icons (`PenLineIcon`, `WrenchIcon`, `CameraIcon`).
- Native browser controls next to styled ones, or off-scale grays/radii/sizes.

## Research before you design

Consult [docs/design-references.md](docs/design-references.md) and established
systems (Material 3, Apple HIG, Shopify Polaris, WCAG 2.2, Baymard, NN/g) before
changing visible UI; cite dated changelogs/releases rather than undated
screenshots. When research conflicts with a rule here, update this file in the
same PR and document what you applied and why. For a large redesign, propose ~3
structurally different options and wait for a choice before coding.

## Before you ship a visible change

`scripts/check-design.py` (run by `./check.sh` and CI) blocks new hard-coded
colors, blue/purple accents, uppercase labels, weights > 600, gradients, native
controls, arbitrary text sizes, UI emoji, `SparklesIcon`, and hype words
(`design_baseline.json` only shrinks). Check the rest by eye:

- [ ] Uses shared components; no one-off styles, nested panels, or stacked cards.
- [ ] Neutral chrome; semantic status color only; badges only for exceptions.
- [ ] Scale-compliant sizes, weights, spacing, radii; `tabular-nums` figures;
      muted mono IDs only (body font in menus).
- [ ] Designed empty, loading (single skeleton), and error states; no layout
      shift or nested modals; tabs/filters in URL.
- [ ] Immediate input feedback, in-place wait status, *Waiting* + **Cancel** on
      busy resources; keyboard, touch-target, and live-region accessible.
- [ ] Short, literal copy with action-named buttons; critiqued screen and
      deleted unnecessary text/UI and obsolete plumbing.
- [ ] Polish stayed refinement, not concealed redesign: fixed broken flows and
      missing states before cosmetic tweaks, and fixed recurring drift at the
      shared token/component level.
- [ ] Researched design-system guidance with links in the PR.
- [ ] Verified in sandbox (dark + light, 1440×900 above-the-fold + iPhone 15)
      with screenshots in the PR and reply.

## Sources

- Linear, [How we redesigned the Linear UI](https://linear.app/now/how-we-redesigned-the-linear-ui)
  and [Behind the latest design refresh](https://linear.app/now/behind-the-latest-design-refresh)
- Vercel, [Web Interface Guidelines](https://vercel.com/design/guidelines),
  [Geist colors](https://vercel.com/geist/colors) and
  [Geist typography](https://vercel.com/geist/typography)
- Stripe, [Designing accessible color systems](https://stripe.com/blog/accessible-color-systems)
- Nielsen Norman Group, [10 usability heuristics](https://www.nngroup.com/articles/ten-usability-heuristics/),
  [Response times: the 3 important limits](https://www.nngroup.com/articles/response-times-3-important-limits/),
  [Progress indicators](https://www.nngroup.com/articles/progress-indicators/) and
  [Error-message guidelines](https://www.nngroup.com/articles/error-message-guidelines/)
- Material Design 3, [Progress indicators](https://m3.material.io/components/progress-indicators/guidelines)
  and [Snackbar](https://m3.material.io/components/snackbar/guidelines)
- Baymard Institute, [UX research articles](https://baymard.com/blog) and
  [Drop-down menu flickering](https://baymard.com/research-articles/dropdown-menu-flickering-issue)
  (300–500 ms hover delay)
- Apple, [Human Interface Guidelines: Feedback](https://developer.apple.com/design/human-interface-guidelines/feedback)
- Shopify Polaris, [Toast](https://shopify.dev/docs/api/app-home/latest/apis/user-interface-and-interactions/toast-api)
- W3C, [WCAG 2.2](https://www.w3.org/TR/WCAG22/) (2.5.8 Target Size, 4.1.3 Status Messages)
- Vercel, [AI SDK `smoothStream`](https://ai-sdk.dev/docs/reference/ai-sdk-core/smooth-stream)
  (releases a stream word by word at a set delay) and
  [Streamdown](https://streamdown.ai/docs) with its
  [animation](https://streamdown.ai/docs/animation) option (completes
  unterminated markdown; words fade in as they mount)
- Apple, [Human Interface Guidelines: Typography](https://developer.apple.com/design/human-interface-guidelines/typography)
  (iOS body text defaults to 17pt)
- The Fountain Institute, [Signs of a vibe-coded UI](https://www.thefountaininstitute.com/blog/signs-vibe-coded-ui)
- [LLM UI Smells & How to Avoid Them](https://gist.github.com/birep/bb865b2799d3f86d55fde62d7911afbb)
  (motivated UI elements, context leakage, fake telemetry, performative copy,
  and second-order AI templates)
- Grant Evans, [UI mistakes AI repeats across 4,000+ sessions](https://x.com/gwevans6/status/2135441238375489556)
  (Dec 2026: concise copy, tooltip-first explanations, zero layout shift,
  non-nested modals, URL-persisted state, and meaningful icons over sparkles)
- Emil Kowalski, [Design Engineering Skills](https://github.com/emilkowalski/skills)
  (frequency-gated motion, ease-out under 300 ms, origin-aware popovers,
  relative timestamps switching to dates after 7 days, and refetch stability)
- Paul Bakaus, [Impeccable](https://github.com/pbakaus/impeccable)
  (heading proximity, themed browser surfaces, and polish triage order)
