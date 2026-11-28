# Determ Scan: design brief

Determ Scan is an iPhone app that controls a Determ Voxel kit, a handheld depth camera. The person pairs the
phone with the kit over Bluetooth, sees what the camera sees, records while walking around a space, and
reviews recordings. Later versions upload a recording and show a 3D mesh of the space.

The app works today but was styled quickly by an engineer. The job is to make it look and feel like a
finished Determ product. Function, wording of errors, and the connection to the kit should stay as they are.

## Run it

```
cd app
npm install
npm run dev        # open the printed address in a desktop browser, ideally at phone width (393 x 852)
```

In a browser there is no kit, so the app runs against a pretend one (`src/kit/FakeKit.ts`). "Find my kit"
finds one kit, Record and Stop work, the timer counts, the tilt bubble moves. The live picture, depth
picture and playback show their empty state, because those come from a real kit over Wi-Fi.
`npm test` runs the screen tests.

## Who uses it and where

One person, standing, holding the kit in one hand and the phone in the other, often walking. Glances, not
reading. Big targets, one obvious action per moment, state readable at arm's length. Rooms can be dim.
Dark is the default look; light mode exists and should keep working.

## Screens and their states

All screens are in `app/src/screens`, shared pieces in `app/src/components`, all styling in
`app/src/styles.css` (plain CSS with variables, no framework).

1. **Find kit** (`FindKit.tsx`). Logo, one button "Find my kit". States: idle, looking ("Looking for
   kits…"), list of kits with signal strength, connecting to one, nothing found after 10 s
   ("No kit found. Is it powered on?"), error (Bluetooth off or refused).
2. **Kit** (`Kit.tsx`), the main screen. Top to bottom today:
   - kit name with the Determ mark, and an online/offline pill
   - banner when the Bluetooth link drops: "Reconnecting. The kit keeps recording."
   - live preview with a switch: Colour, Depth (and soon 3D, see below)
   - tilt indicator (bubble level and degrees)
   - camera state line: "Starting the camera…" for about 13 s after connecting, or an error
   - the Record button; while recording a Stop button, a mm:ss timer, size so far, and
     "Stops at 5:00" from 4:30
   - free space on the kit
   - Wi-Fi card, only when the kit is offline: hotspot name, password, Join, error line
   - Recordings list: length, size, date and time, Delete (asks first). Tapping a row opens playback.
   - "Use a different kit"
   - before the first status arrives the screen shows only the name and "Connecting…", or the reason
     it cannot connect followed by "Trying again…"
3. **Playback** (`components/Player.tsx`), full-screen over the Kit screen: the recording's pictures as a
   moving image, Play again, Close, empty state when the kit is not reachable.

## Being added now (please design for these)

- A third preview mode, **3D**: a live coloured point cloud the person can orbit with one finger and pinch
  to zoom, with a Reset view button.
- **Sliders and settings** for the preview: range (how far the 3D and depth views reach, 1 to 7 m), point
  size, and an exposure choice (auto, 10 ms, 5 ms, 2.5 ms). These need a home that does not crowd the
  Record button, for example a sheet or a collapsible row under the preview.
- Later: an Upload button per recording with progress, a Scans list (uploading, building, ready, failed),
  and a full-screen 3D mesh viewer with a share link.

## Brand

Taken from determtech.com.

| Role | Dark | Light |
|---|---|---|
| Background | `#0f1115` | `#f9fafb` |
| Surface | `#151619` | `#ffffff` |
| Hairline | `#262a33` | `#e2e7ee` |
| Text | `#f9fafb` | `#0f1115` |
| Secondary text | `#838b9e` | `#50576b` |
| Accent (coral) | `#ff5147` | `#ff5147` |

Typeface on their site: Inter. The app currently falls back to the system font; bundling Inter is welcome.
The mark is in `brand/` (two SVGs, for dark and light backgrounds) and as a component in
`app/src/components/Logo.tsx`. The app icon is `brand/app-icon-1024.png`.

Record is the one loud control. Today it and the accent are the same coral; if that reads as "everything
is urgent", change the accent use, not the Record button.

## What can change, and what should not

Free to change: `styles.css`, layout and markup inside the screens and components, icons, motion, new
presentational components, fonts.

Please keep:
- `src/kit/*` and `src/store.ts` (the link to the kit) and the props each screen receives.
- The texts and button names the tests look for (`src/App.test.tsx`). If a label should change, change
  the test with it and say so.
- Error sentences that come from the kit are shown as they arrive; style them, do not rewrite them.
- The picture from the kit is turned 180 degrees with the `flipped` class, because the camera sits upside
  down in the kit. Keep that class on any picture or 3D view that comes from the kit.
- Colour preview is 16:9. Depth is 10:9 and must not be cropped.
- Safe areas: the app draws under the status bar and home indicator (`env(safe-area-inset-*)`).
- It must work at 375 pt width and with Dynamic Type one or two steps up.

## What to hand back

Changed files under `app/src` (or a patch), any font files with their licence, and a short note of
anything in the list above that had to change.
