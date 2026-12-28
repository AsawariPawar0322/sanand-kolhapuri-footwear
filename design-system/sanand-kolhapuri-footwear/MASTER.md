# Design System: Sanand Kolhapuri Footwear

Generated using installed skill `.agents/skills/ui-ux-pro-max`.

## Design Dials
- **Variance:** 8/10 — Bold / Asymmetric (Kinetic Editorial Storefront)
- **Motion:** 7/10 — Standard (respects `prefers-reduced-motion: reduce`)
- **Density:** 4/10 — Standard (storefront), higher density for Owner ops tables

## Color Tokens (AA Contrast Verified)
| Role | Hex | CSS Variable |
|---|---|---|
| Primary | `#1C1917` | `--color-primary` |
| On Primary | `#FFFFFF` | `--color-on-primary` |
| Secondary | `#44403C` | `--color-secondary` |
| Accent / Gold | `#A16207` | `--color-accent` |
| Background | `#FAFAF9` | `--color-background` |
| Foreground | `#0C0A09` | `--color-foreground` |
| Card | `#FFFFFF` | `--color-card` |
| Muted Foreground | `#57534E` | `--color-muted-foreground` |
| Border | `#D6D3D1` | `--color-border` |
| Destructive | `#DC2626` | `--color-destructive` |
| Focus Ring | `#A16207` | `--color-ring` |

## Typography
- **Storefront Display:** `Anton` (kinetic lookbook headlines)
- **Storefront Body:** `Space Grotesk`
- **Ops Dashboards Display / Body:** `Cormorant Garamond` / `Plus Jakarta Sans`

## Pre-Delivery Accessibility & UX Rules Applied
- Skip-to-main-content link on nav-heavy pages
- Universal `:focus-visible` indicator on links, buttons, chips, inputs, cards
- `scroll-padding-top` so sticky headers never obscure focused elements (WCAG 2.2 AA)
- `@media (prefers-reduced-motion: reduce)` disabling non-essential orb/float/parallax animations
- `role="alert" aria-live="polite"` on dynamic alert banners
- `text-wrap: balance` on multi-line display headings
- Minimum 44px touch target sizing on key mobile buttons & adequate spacing (`>= 8px`)
- Crisp inline SVG icons & brand logos (zero emoji UI icons)
