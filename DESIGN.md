# UI notes

The interface is an operations console for one owner of a small infrastructure: quiet, legible, dense. The main path is finding a device and correcting its record without leaving the application.

## Colours and type

The header bar and the sign-in panel are dark in both themes. Colour tokens are defined once, in `:root` in `infra/static/infra/main.css`; `admin-theme.css` mirrors them. Light and dark follow the system, and a switch in the sidebar overrides that per browser. Teal (light) and mint (dark) are used for links, the current location and the primary action. State is always shown with text, not colour alone. Text should meet AA contrast in both themes.

System sans for controls and prose, monospace for identifiers and measurements.

## Layout

- Desktop: top bar with search and a fixed sidebar.
- Below 60rem: one sticky header row (logo, Search, Menu); the sidebar becomes a drawer.
- Below 44rem: tables become labelled cards, empty fields are hidden, nothing scrolls sideways.
- Without JavaScript the navigation stays in the page flow.

Panels are flat with a border and a one-pixel shadow. Only the search dialog, the assistant panel and the mobile drawer float.

## Behaviour

- One primary action per page; row actions are quiet and labelled.
- Destructive actions have a confirmation page that says what else is lost.
- A double submit is ignored while the first request is on its way; a refused save scrolls to the first field to fix, and the device form asks before leaving with unsaved changes.
- Optional browser features (camera scanning, copy buttons) appear only where they work.
- Errors stay on the form; empty lists explain the next step.
- Forms refuse to overwrite data changed after they were opened.
- A duplicate IP is confirmed explicitly.
- The assistant is a chat: conversations on the side, the composer at the bottom, suggestions only while empty.
- The device list keeps filters in the URL. Quick search says why each result matched and lists exact IP matches separately.
- Native form submission, visible focus, Escape closes overlays. Background requests show a loading state and explain failures.
- Only the drawer and assistant panel slide, and not with reduced motion.
- Show timestamps next to operational claims. No gradients or decorative widgets.

## Accessibility

Controls are at least 24px and 36px with a mouse; on phones and touch screens 44px. Not yet tested with a screen reader or an IME.

Everything, including removing devices and racks, accounts, API tokens, two-factor sign-in and the audit log, is done in the application. Django administration is optional and uses the same colours, theme choice, header and sidebar.
