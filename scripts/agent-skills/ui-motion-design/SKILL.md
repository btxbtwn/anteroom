---
name: ui-motion-design
description: Design or refine web and native UI, interaction feedback, transitions, animated charts, and motion graphics. Use for visual polish, UI component selection, animation implementation, or motion accessibility reviews. Skip routine logic changes with no visual effect.
---

# UI and motion design

Start with the task a person is trying to finish. Inspect the current screen at
its actual size, the project's design rules, nearby shared components and the
installed dependencies. Identify the primary action and what must remain in
view while it runs.

## Make the static states work

- Establish hierarchy with alignment, type, spacing and contrast. Reuse the
  product's surfaces, controls and tokens. Preserve visible keyboard focus.
- Sketch the relevant states with realistic content. Try a long title, an
  empty result, a delayed response and an error. Keep controls stable while
  labels change. Reserve space for progress only where it prevents a jump.
- Keep previous rows visible while filtering, sorting or paginating instead of
  collapsing a list to a spinner and back. Set explicit dimensions or
  `aspect-ratio` on uploaded images and `flex-shrink: 0` on avatars.
- For agent UI, distinguish pending approval, work in progress and confirmed
  results with text. Keep cancellation reachable. Never imply success from
  elapsed time, an animation ending or a request being sent.
- For a chart, make units, time range and exact values available without
  hover. Preserve the scale and avoid animating through fictitious values.

## Choreograph a change

Name the trigger, the element that changes and its resting state. Choose a
single cue that explains where attention should move. A floating panel can
rise a few pixels from its launcher. A docked panel can fade into place
without moving the controls beside it. Skip motion on routine data refreshes,
keyboard-initiated shortcuts, command palettes and other 100+/day actions. In a
toolbar, skip tooltip delay and entrance animation once one tooltip is already
open.

Use existing timing tokens first. Stay under 300 ms for UI controls (press
feedback 100–160 ms, tooltips/popovers 125–200 ms, dropdowns 150–250 ms; only
modals, drawers and toasts may reach 400–500 ms). Never use `ease-in` on UI —
use strong `ease-out` (`cubic-bezier(0.23, 1, 0.32, 1)`) for enter/exit,
`ease-in-out` for on-screen movement, and `cubic-bezier(0.32, 0.72, 0, 1)` for
drawers and sheets. Start entrances from `scale(0.95–0.97)` and `opacity: 0`
(never `scale(0)`), anchor popover and dropdown `transform-origin` to the
trigger (modals stay centered), and use subtle `:active` press feedback
(`scale(0.97)`, ~150 ms `ease-out`) on pressable buttons. Keep the final state
as the base style. For example, for a panel that mounts or leaves display:none
on open:

```css
@media (prefers-reduced-motion: no-preference) {
  .panel[data-open] { animation: panel-enter 150ms ease-out; }
  @keyframes panel-enter {
    from { opacity: 0.7; transform: translateY(4px); }
  }
}
```

Use a wrapper if another interaction owns the transform. For reversible
changes on a mounted element, transition only the properties that change.
Apply state, focus and hit testing immediately. Cancel obsolete work on
interruption or unmount. Avoid timers that duplicate CSS durations.

Consult [the reference guide](references/resources.md) when selecting a
component, comparing interaction patterns or producing a rendered asset.
For video, block out key poses in frames, preview the first and last frame
and render a short sample at the delivery size before the full export.

## Verify

Exercise keyboard and touch, narrow and wide layouts, rapid reversal and
reopening during a pending request. Test normal and reduced motion, including
a preference change while open. Check that the same content and controls
remain usable. Inspect a recording or browser animation timeline for jumps
and repeated entry on updates. Check layout and paint costs if frames drop.
Capture settled states and report what was actually tested.
