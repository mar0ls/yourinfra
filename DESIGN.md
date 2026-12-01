---
name: YourInfra
colors:  # light / dark; the source of truth is :root in infra/static/infra/main.css
  bg: ['#f4f6f5', '#0e1312']
  panel: ['#ffffff', '#161d1b']
  text: ['#15201d', '#e9f0ed']
  muted: ['#52645d', '#9db0a8']
  primary: ['#0b6e5f', '#7ee2bf']
  danger: ['#ad1f2d', '#ff9f9f']
  warning: ['#7d4e00', '#f3cd7b']
  ring: ['#1d5fd6', '#8ae4ff']
typography:
  body: {fontFamily: 'system-ui, sans-serif', fontSize: '0.9375rem'}
  mono: {fontFamily: 'ui-monospace, monospace'}
spacing: {1: '0.25rem', 2: '0.5rem', 3: '0.75rem', 4: '1rem', 5: '1.5rem'}
rounded: {panel: '0.625rem', control: '0.375rem'}
---

## Overview
An operations console for the owner of a small infrastructure: quiet, legible, dense. The path that matters most is finding a device and correcting its record without leaving the application.

## Colors
Light and dark follow the system; a switch in the sidebar overrides it per browser. Teal (light) and mint (dark) are reserved for links, the current location and the primary action. Semantic states always carry text, never colour alone. Text meets AA contrast in both themes.

## Typography
System sans for controls and prose, monospaced for identifiers and measurements.

## Layout
Desktop: a top bar with search and a fixed sidebar. Below 60rem: one sticky header row with the logo, Search and Menu; the sidebar becomes a drawer. Below 44rem tables become labelled cards, empty fields are hidden and nothing scrolls sideways. Without JavaScript the navigation stays in the page flow.

## Elevation & Depth
Flat panels with a border and a one-pixel shadow. Only the search dialog, the assistant panel and the mobile drawer float.

## Components
One primary action per page. Actions on a row are quiet and labelled. Destructive actions have their own confirmation page that says what else is lost. Errors stay on the form; empty lists explain the next step. Forms refuse to overwrite data that changed after they were opened. A duplicate IP is confirmed explicitly, never silently accepted or banned.

Inventory screens: the device list keeps filters in the URL, with one-click presets. Quick search (Ctrl K or Cmd K) says why each result matched, separates exact IP matches from longer addresses and offers Edit on each result. The rack view shows service state on each device and turns free units into "add here" links.

Detail pages for a device share a header and tabs. The assistant opens in a side panel or its own page. Diagnostics are an explicit read-only option; reports link to the inventory and show the time window and freshness.

## Motion & Interaction
Only the drawer and assistant panel slide, and not when reduced motion is requested. Native form submission, visible focus, Escape closes overlays. Anything fetched in the background shows a loading state and explains a failure.

## Do's and Don'ts
Show timestamps with operational claims. No gradients or decorative widgets.

## Accessibility Constraints & Accepted Debt
Keep state labels readable without colour. Controls are at least 24px; form controls and phone actions 44px. Screen-reader and IME testing remain unverified until exercised. Accounts, and deleting devices or racks, are still handled in Django administration, which shares the application's colours, theme choice, header and sidebar and groups its tables by what they are for.

## Research Log
RackTables rack view and inventory concepts were reviewed, and the public descriptions of Rackpad and Homelable. An external monitor (`uptime-mini`) supplies monitor phases and measurement timestamps; see the README for its API. No external visual assets copied.
