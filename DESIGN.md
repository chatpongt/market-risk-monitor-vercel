---
version: alpha
name: Market Risk Terminal
description: Dark, data-dense financial terminal for the Market Regime & Fragility Monitor and the Iran Conflict Daily Dashboard.
colors:
  primary: "#3B82F6"
  primary-text: "#60A5FA"
  secondary: "#94A3B8"
  tertiary: "#10B981"
  neutral: "#0B0E14"
  surface: "#121722"
  surface-elevated: "#171D2B"
  on-surface: "#E2E8F0"
  on-surface-strong: "#F8FAFC"
  on-primary: "#FFFFFF"
  warning: "#F59E0B"
  error: "#EF4444"
typography:
  headline-lg:
    fontFamily: Inter, Noto Sans Thai
    fontSize: 24px
    fontWeight: 700
    lineHeight: 1.3
    letterSpacing: -0.02em
  headline-md:
    fontFamily: Inter, Noto Sans Thai
    fontSize: 22px
    fontWeight: 700
    lineHeight: 1.3
  title-md:
    fontFamily: Inter, Noto Sans Thai
    fontSize: 15px
    fontWeight: 600
    lineHeight: 1.4
  body-md:
    fontFamily: Inter, Noto Sans Thai
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.6
  body-sm:
    fontFamily: Inter, Noto Sans Thai
    fontSize: 12px
    fontWeight: 400
    lineHeight: 1.5
  label-md:
    fontFamily: Inter, Noto Sans Thai
    fontSize: 14px
    fontWeight: 500
    lineHeight: 1.6
  data-md:
    fontFamily: IBM Plex Mono
    fontSize: 15px
    fontWeight: 600
    lineHeight: 1.4
    fontFeature: '"tnum" 1'
  data-sm:
    fontFamily: IBM Plex Mono
    fontSize: 11px
    fontWeight: 400
    lineHeight: 1.4
    fontFeature: '"tnum" 1'
rounded:
  sm: 6px
  md: 8px
  lg: 14px
  xl: 18px
  full: 9999px
spacing:
  xs: 4px
  sm: 8px
  md: 16px
  lg: 24px
  xl: 32px
  gutter: 20px
  margin: 24px
  margin-mobile: 16px
  max-width: 1280px
  tap-target: 48px
components:
  page:
    backgroundColor: "{colors.neutral}"
    textColor: "{colors.on-surface}"
    typography: "{typography.body-md}"
  badge-warning:
    textColor: "{colors.warning}"
    typography: "{typography.body-sm}"
    rounded: "{rounded.full}"
  badge-error:
    textColor: "{colors.error}"
    typography: "{typography.body-sm}"
    rounded: "{rounded.full}"
  card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.on-surface}"
    rounded: "{rounded.xl}"
    padding: 20px
  card-hover:
    backgroundColor: "{colors.surface-elevated}"
  tab:
    textColor: "{colors.secondary}"
    typography: "{typography.label-md}"
    height: 48px
    padding: 16px
  tab-selected:
    textColor: "{colors.primary-text}"
  nav-link:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.secondary}"
    rounded: "{rounded.md}"
    height: 48px
    padding: 14px
  value-badge:
    textColor: "{colors.on-surface-strong}"
    typography: "{typography.data-md}"
    rounded: "{rounded.sm}"
    padding: 8px
  status-live:
    textColor: "{colors.tertiary}"
    typography: "{typography.body-sm}"
---

# Market Risk Terminal

## Overview

A calm, professional dark terminal for market-risk monitoring. The audience is an individual investor reading dense data quickly, often in Thai, on desktop and phone. The UI should feel precise and trustworthy, not flashy: data is the hero, and decoration comes only from translucent layers and soft luminous gradients behind the content. Motion is restrained and purposeful (calm "breathing" for live status, short reveals when content appears) and never competes with numbers.

## Colors

- **Primary (#3B82F6):** Signal blue used for the selected tab indicator, focus rings and chart accents. Use the lighter **Primary Text (#60A5FA)** when blue is used as text on dark surfaces.
- **Secondary (#94A3B8):** Slate for muted text, captions, metadata and inactive tabs. It keeps AA contrast on every surface.
- **Tertiary (#10B981):** Emerald for live status and positive or de-escalation signals.
- **Neutral (#0B0E14):** Page background, overlaid with faint blue and emerald radial gradients.
- **Surface (#121722) / Surface Elevated (#171D2B):** Card layers. Elevated is used on hover.
- **Warning (#F59E0B) / Error (#EF4444):** Risk and escalation signals only. Never use them for decoration.

## Typography

Inter carries headings and body text, with Noto Sans Thai as the Thai fallback so mixed Thai/English lines share one rhythm. IBM Plex Mono with tabular numerals is used for every number (values, axes, dates) so digits align in columns. Body text is 14px and the smallest text is 11px, used only for chart axis ticks.

## Layout

A fixed max-width container of 1280px with 24px side margins (16px below 640px). Chart cards sit in an auto-fit CSS grid with a 320px minimum column and a 20px gutter, collapsing to a single column on phones. The tab bar stays on one row and scrolls horizontally when it does not fit. Every interactive control is at least 48px tall.

## Elevation & Depth

Depth comes from tonal layers and hairline borders (slate at 14% opacity) rather than heavy shadows. The sticky header is a translucent layer with a 16px backdrop blur. Cards get a soft, low-opacity drop shadow and a brighter blue border on hover.

## Shapes

Soft but disciplined corners: 18px for cards, 14px for summary tiles, 8px for buttons and links, 6px for value badges, and full pills for status chips.

## Components

- **Card:** Surface background, title and Thai subtitle at top left, latest value badge at top right, and a 220px chart area.
- **Tab:** Text-only button, 48px tall. The selected tab uses Primary Text plus a 3px underline drawn with a border, so it is never indicated by colour alone.
- **Nav link:** 48px outlined button linking back to the main monitor.
- **Value badge:** Mono, tabular numerals, on a subtle slate tint.
- **Status live:** Emerald dot with a calm pulse, plus the update date.

## Motion

Motion tokens (applied in CSS, only inside `prefers-reduced-motion: no-preference`; colour transitions stay on for everyone):

```yaml
motion:
  duration-fast: 150ms
  duration-base: 280ms
  duration-reveal: 360ms
  duration-chart: 550ms
  duration-pulse: 2200ms
  stagger-delay: 40ms
  easing-standard: ease
  easing-emphasized: cubic-bezier(0.22, 1, 0.36, 1)
  easing-pulse: ease-in-out
```

- Panel enter: fade and 8px rise, `duration-base`, `easing-emphasized`.
- Card reveal: fade and 12px rise, `duration-reveal`, staggered by `stagger-delay` per card.
- Card hover: 3px lift, `easing-emphasized`.
- Live dot: opacity and scale pulse, `duration-pulse`, `easing-pulse`.
- Charts: `duration-chart` draw-in, disabled entirely under reduced motion.

## Do's and Don'ts

- Do keep WCAG AA contrast (4.5:1) for all text, including captions and footers.
- Do make every tap target at least 48px tall.
- Do show the selected tab with a shape (underline), not colour alone.
- Do animate only `opacity` and `transform`.
- Don't flash or pulse faster than once a second.
- Don't use Warning or Error colours for anything other than risk signals.
- Don't show a number without its source and data date.
