# LifeBridge Design Direction (`DESIGN.md`)

## Aesthetic & Tone
Editorial clinical clarity inspired by print medical records and modern research tools (NotebookLM, Claude, Perplexity). Calm, high-trust, zero decorative filler.

## Color System
- **Canvas:** `#FAF9F6` (warm archival paper)
- **Surface:** `#FFFFFF` (crisp sheet for active composer & proof viewer)
- **Ink (Primary):** `#141413` (WCAG AAA on canvas/surface)
- **Muted (Secondary):** `#5C5A55` (WCAG AA+)
- **Hairline Divider:** `#E6E3DC`
- **Primary Accent:** `#0F5C4D` (deep clinical spruce — reserved strictly for primary CTA, active tab indicator, and citation links)
- **Semantic Status (used strictly for real verification outcomes):**
  - Conflict / Danger: `#A61C1C` on `#FDF2F2`
  - Needs Human Check: `#8A5300` on `#FEF7E6`
  - Verified / Clear: `#0F5C4D` on `#EDF7F4`

## Typography
- **Display / Headings:** `Newsreader` (editorial serif) using fluid `clamp()` scales (`clamp(1.65rem, 3vw, 2.5rem)` for hero title, `clamp(1.1rem, 1.5vw, 1.35rem)` for section titles).
- **UI & Body:** `Plus Jakarta Sans` at comfortable reading line-height (`1.6`) with `max-w-[65ch]` measure on prose.
- **Data / Codes:** `ui-monospace` only for RxCUI codes, lab units, and timestamps.

## Layout & Anti-Slop Rules
1. **Progressive Disclosure (No Empty Multi-Column Wall):** Initial state is a single centered intake composer (`max-w-2xl`) with zero empty placeholder panes.
2. **Fluid 2-Column Workspace After Run:** Once verification runs, transitions to an asymmetric 2-column reading workspace (`minmax(0, 1.55fr)` primary verified document + `minmax(300px, 1fr)` sticky source proof rail), collapsing smoothly across tablet and mobile widths without a `100vh` trap.
3. **Flat Hierarchy (No Card-in-Card Slop):** Use hairline rules (`border-b`) and spacing instead of nested rounded cards, gradients, or drop shadows.
4. **Minimal Chrome:** Header contains only the wordmark and a single overflow/settings menu + API key indicator when missing.
