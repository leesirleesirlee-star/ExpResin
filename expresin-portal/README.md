# ExpResin Portal

Vue 3 + Vite frontend workbench for the ExpResin pipeline — welcome/sign-in,
experiment setup, recognition review, experiment archive, admin console,
in-app API docs and the Jarvis glass-orb voice console (`/jarvis`). Talks to the
FastAPI backend in `../expresin-pipeline/` (port 8000) and, for voice, to the
realtime bridge in `../expresin-voice/` (port 8010).

## Stack

- Vue 3 (`<script setup>` SFCs) + Vue Router 4
- Vite 8 — dev server with HMR, no state loss on code edits
- No UI framework: all styling is hand-rolled on the warm design-token system
  in `src/styles/tokens.css` (Claude/Anthropic-style warm palette)

## Quick Start

```bash
npm install
npm run dev      # http://localhost:5173
npm run build    # production build (also the syntax safety net)
npm run preview  # serve the production build locally
```

The portal calls the backend directly at `http://127.0.0.1:8000` (override
with `VITE_API_BASE`, see `src/data/api.js`); when the backend is unreachable
it degrades to bundled demo/fallback data under `public/data/` where available.

The Jarvis page and the floating orb talk to the realtime voice bridge at
`http://127.0.0.1:8010` (override with `VITE_VOICE_API_BASE`). Start it with the
command in `../expresin-voice/README.md`; without it, the orb still renders and
text submissions fall back to the portal chat.

## Source Layout

| Path | Description |
|---|---|
| `src/views/` | Route pages: `WelcomeView` / `AuthView` (entry), `HomeView`, `VoiceLabView` (`/jarvis` glass orb), `SetupView` (New Experiment), `RecognizeView` (Data Recognition), `ArchiveView` / `ArchiveDetailView`, `AdminView`, `ApiDocsView` |
| `src/components/voice/` | Jarvis voice UI: `GlassOrbStage` (full-screen `/jarvis`), `FloatingVoiceOrb` (draggable global orb), and the WebGL `glass/` renderer, shaders and voice-state model |
| `src/data/stepfunRealtime.js` | StepAudio/StepFun realtime client: mic capture, PCM streaming, playback and interruption, captions and playback-rate control |
| `src/layouts/WorkbenchLayout.vue` | Three-column workbench (form · chat · inspector) with the shared header bar used by the wizard pages |
| `src/components/` | Reusable panels: `ChatPanel`, `DynamicForm`, `MappingInspector`, `TemplateForm`, `MetadataInspector`, `StatusBar`, `AppHeader`, base modals/fields |
| `src/router/` | Routes, login guard and navigation-direction logic that drives page transitions |
| `src/data/` | API client, session state and demo fallback data |
| `src/styles/` | `tokens.css` (design tokens v1.1, warm palette) and `base.css` (globals incl. all page-transition classes) |

## UI Architecture Notes (read before touching layout/transitions)

- **Wizard step indicator** — the `Setup → Recognize → Archive` header steps follow the
  classic Steps anatomy: numbered circular indicators, connectors tinted
  behind the current step and muted ahead, completed steps swap their number
  for a check, the current step carries `aria-current="step"`. Both wizard
  pages (`/setup`, `/recognize`) share one component and one active-step id,
  so the bar's resting position is pixel-identical across pages.
- **Zero-shift wizard transitions** — pages transition horizontally with the
  top-nav direction (`page-left` / `page-right`), but hops *between the two
  wizard pages* use `page-none` (pure opacity cross-fade, no translation) so
  the shared step bar never slides. All transition classes live only in
  `src/styles/base.css` and apply to the `.page-stage` wrapper in `App.vue`;
  view-scoped styles must not re-declare `position` on `.page`.
- **Header bar grid** — `WorkbenchLayout`'s bar is a
  `minmax(0,1fr) auto minmax(0,1fr)` grid: the step bar stays centered
  regardless of title/action widths.
- **Voice orb layers** — the floating orb is mounted once in `App.vue` for the
  four workflow routes. Its canvas uses `v-show`/`display` rather than `v-if` so
  the WebGL context survives page changes, and every floating element is
  `position: fixed` so it is not trapped by transformed ancestors. The
  composer morph measures both the orb and panel rects and animates with WAAPI;
  keep those elements out of containers that add `transform`, `filter` or
  `backdrop-filter`.
