# Determ Scan: design pass, what changed

Design board with every state: https://claude.ai/artifact/Dn2PT5LzHYKGzqLwsSjG8P

## Changed
- `styles.css` rewritten: tokens for dark and light, Inter bundled, all sizes in rem from `-apple-system-body` (follows Dynamic Type).
- Coral is now only for recording: the Record disc, the timer dot, and a coral edge on the preview while recording. Primary buttons are white on dark, black on light. Error text uses a lighter red (#ff8178 dark, #c42b1f light) so it never reads as a control. Light-mode greens and ambers are darkened to pass 4.5:1.
- Kit screen: Record and Stop sit in a fixed dock at the bottom (timer, size, "Stops at 5:00" chip), so they never scroll away. Tilt and free space are two tiles under the preview; the bubble turns green within 2°.
- Find kit: centred mark with a scanning pulse, signal bars next to dBm, "Find my kit" pinned at the bottom under the thumb.
- Playback: big "Play again" button, pill Close, date shown as "28 Nov, 14:15".
- Icons are inline SVGs in `components/Icons.tsx`.

## Tilt: a 3D model of the kit
- `components/Tilt.tsx` + `components/kitScene.ts`: the bubble level is replaced by a 3D Voxel kit (after the product photo) that leans exactly as the real kit does, standing on a level ring, with the degrees and the lean in words ("Level", "Lens tipped up", "Leaning left").
- It shows lean only, never heading, so the lens always faces you and drift in the gyro cannot spin it.
- three.js is new (`three` 0.170). It loads in its own chunk after the screen appears (about 135 KB gzipped). Where WebGL is missing it falls back to the old bubble.
- **Your model:** export a .glb with +Y up and the lens facing +Z, put it in `src/assets/kit.glb` and set `KIT_MODEL_URL` at the top of `Tilt.tsx`. It is centred and scaled for you. Until then the kit is drawn from simple shapes.
- **Check on a real kit:** which IMU axis points out of the lens is a guess (kit z up, kit y out of the lens). If the model or the words lean the wrong way, change the three `KIT_X/Y/Z` lines in `kitScene.ts` (and the words in `lean()` in `Tilt.tsx`).
- Free space moved from its tile to the line above Record: "208.0 GB free on the kit · up to 5 min".

## Added, not mounted yet (for the coming features)
- `components/PointCloud.tsx`: canvas 3D view, one-finger orbit, pinch zoom, Reset view. It has the `flipped` class, and drag directions are mirrored to match.
- `components/PreviewSettings.tsx` + `components/Sheet.tsx`: bottom sheet with Range (1 to 7 m), Point size and Exposure (Auto / 10 / 5 / 2.5 ms). It only holds values.
- CSS for upload progress, Scans badges (`.progress`, `.badge.ok/.bad/.busy`). The mesh viewer and Scans list are on the board only.

## Brief items that changed
- Tests: none changed. All 21 screen tests pass unchanged.
- New copy (not error text): "Ready. Up to 5 minutes." / "Waiting for the camera" above the shutter, and the "Live" badge. The online pill now reads "Online"/"Offline" (was lower case).
- Recording rows show "28 Nov, 14:15" instead of the raw "20261128_141503".
- Kept: `src/kit/*`, `store.ts`, screen props, kit error text shown as it arrives, `flipped` on every kit picture, 16:9 colour, 10:9 uncropped depth, safe areas.

## Already there before this pass
`src/kit/protocol.test.ts` imports `../../../kit/tests/vectors.json`, which was not in the zip, so that suite and `tsc --noEmit` fail on that file only.

## Font
`src/fonts/InterVariable-latin.woff2` (Inter 4, Latin subset, from @fontsource-variable/inter), licence in `src/fonts/OFL.txt`.
