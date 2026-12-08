# MELO ONE UI-001 visual system

## Mode

Operate. The interface is a working local tool; task clarity, state, keyboard access, and real evidence outrank ornament.

## Direction

Assigned direction from Impeccable concept seed `15f75cc4`, candidate 3 of the grounded direction list: a night dispatch chart translated into a Jarvis workspace. The world contributes only type character, palette, density, and one signature move. Navigation and controls remain familiar web controls.

The first viewport is a three-part working shell: a left navigation/history rail, a conversational work area, and a right mission-track rail. MELO ONE is the product identity; Jarvis is only the current assistant name. The signature move is the mission route: `Pedido → Executor → Verificação → Entrega`, shown as a line with stateful nodes and real event labels, never as a fabricated percentage.

## Palette

```json
{
  "ink": "#f4f4f5",
  "muted": "#a7acb8",
  "canvas": "#101114",
  "surface": "#181a1f",
  "surfaceRaised": "#24262b",
  "line": "#353a44",
  "blue": "#60A5FA",
  "blueStrong": "#3b82f6",
  "blueSoft": "#1e3a5f",
  "cyan": "#77e6d0",
  "amber": "#f3bb62",
  "red": "#ff7d8c"
}
```

Blue is the shell and selection color; cyan marks completed evidence; amber marks active work; red marks failure. All status colors carry meaning and are paired with text.

## Typography and density

- `Segoe UI Variable` is the primary Windows interface face with a deliberate, legible rhythm; `ui-monospace` is reserved for IDs, paths, and event labels.
- Body text stays readable at 14–16px with a 65–75ch measure where prose expands.
- The shell is compact but not compressed: 8px base rhythm, 16–28px section gaps, 12px control radius.
- Surfaces use quiet borders and soft offset shadows; no gradient text, decorative glass, emoji, or block shadows.

## Interaction and states

- New mission is the primary action; the composer supports multiline input and file attachments.
- History rows show actual broker status and time. Reload repopulates them from the local API.
- The route animates only on a status change, with a small node pulse; reduced motion removes the pulse.
- Loading, empty, failed, and disabled states are explicit. Logs/events are behind an optional “Detalhes técnicos” disclosure.
- Artifact links use the broker workspace and the API's bounded artifact route; the UI never constructs arbitrary filesystem URLs.

## Challenger review

- `digital-design-canon-monochrome-product-marketing`: declined. It loses working-category identification and clarity; keep its discipline of pairing a claim with visible evidence in final delivery cards.
- `pop-culture-shelf-doujin-event-catalog`: declined. It loses both axes; keep its discipline of dense, traversable history rows without turning the shell into a catalog.
- `wayfinding-cartography-signage-terminal-yellow-wayfinding`: competitive on audience identification, not product clarity. Keep its decision-point language; translate yellow wayfinding into Jarvis blue and retain the conversational workspace.
- `notation-diagram-systems-orienteering-map`: competitive on product clarity, not audience identification. Keep a fixed terrain/state layer with a route overlay; do not turn the UI into a map.
- `rw-manual-acetate-tab-board`: declined. It loses both axes; raise Jarvis with explicit layer semantics for pending, error, and delivered states.
- `variable-font-specimen`: declined. It loses both axes; raise Jarvis with a measurable type scale and reserve monospace for actual data.

## Quality bar

At a glance, the product must read as a local mission workspace, not a poster, terminal costume, or generic dashboard. A user can submit a request from the first viewport, see the real state route, reload into history, and reach the delivered artifact without a technical detour.
