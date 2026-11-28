<p align="center"><img src="design-handoff/brand/app-icon-1024.png" width="120" alt="Determ Scan icon"></p>

# Determ Scan: an iPhone app for the Determ Voxel kit

Determ Scan turns an iPhone into the remote control for a [Determ](https://determtech.com) Voxel kit, the
handheld depth camera. Find the kit over Bluetooth, see what it sees in colour, depth or as a live 3D point
cloud, record while you walk around a space, play recordings back, and build a 3D model of a recording on
the kit itself.

Published by FLOWXR PTE. LTD. with Determ's permission to use the Determ name and mark.

**Get the app:** <https://testflight.apple.com/join/kRvvuggp> (TestFlight, iPhone, iOS 15 or later)

No kit yet? Tap **Try without a kit** on the first screen to look around with a pretend one.

## What you need

- A Determ Voxel dev kit (Jetson Xavier NX with the Orbbec Femto Bolt camera and the vendor's software as shipped).
- An iPhone with the app from the link above.
- A Mac, once, to put the kit's half of the app (the "agent") on the kit.

## Set up the kit (once, about two minutes)

The app talks to a small program on the kit. Install it from a Mac:

1. Connect the kit to the Mac with an Ethernet cable and power it on. It answers at `192.168.2.2`.
   If yours has another address, put `KIT_HOST=<address>` in front of the commands below.
2. Get this repository and run the installer:

   ```sh
   git clone https://github.com/flowsxr/determ-voxel-kit-ios.git
   cd determ-voxel-kit-ios
   ./kit/install.sh
   ```

   It signs in with the kit's vendor default login, copies `kit/agent` to `/opt/determ-agent`, and starts
   it as a service (`determ-agent`) that also starts whenever the kit powers on. It ends by printing the
   service's first log lines.
3. Optional, for 3D models built on the kit. The kit must be online, and this downloads about 150 MB to it:

   ```sh
   ./kit/install_mesh.sh
   ```

Then open the app, tap **Find my kit**, and pick your kit. To see the live picture, the phone and the kit
must be on the same Wi-Fi network; the app offers the networks the kit can see and sends the password to
the kit over Bluetooth.

Good to know:

- Only one program can use the camera. While the agent runs, the vendor's Flowbit client is stopped.
- Recordings are kept on the kit in `/home/determtech/determ_scan/recordings`.
- To undo everything and put the vendor's client back: `./kit/uninstall.sh`. Recordings are kept.
- Anyone near the kit with the app can connect to it. Treat it as a development tool.

## What is in this repository

| Folder | What it is |
|---|---|
| `app/` | The iPhone app: React and TypeScript, wrapped with Capacitor. |
| `kit/` | The agent that runs on the kit (Python), its installer and its tests. |
| `design-handoff/` | The design brief, brand assets and the design pass that the app's look comes from. |
| `samples/` | Pictures from the kit's camera used while tuning exposure and depth. |
| `*.py` at the top | Mac tools for the kit: live viewers, and turning recordings into meshes and room models. |

### The app

```sh
cd app
npm install
npm run dev      # in a desktop browser, with a pretend kit
npm test
npm run ios      # build and install on a connected iPhone (set TEAM to your Apple team id)
```

### The kit agent

```sh
python3 -m pytest kit/tests      # needs pytest; some tests also need numpy
```

### Mac tools

Each file starts with what it does and how to run it. The main ones:

- `voxel_viewer.py`: live colour, depth and voxel view of the kit in a browser, with recording.
- `imu_viewer.py`: a 3D model of the kit that follows the real one.
- `reconstruct.py`, `texture_mesh.py`: fuse a recording into one surface and paint it with the colour pictures.
- `find_objects.py`, `build_scene.py`, `view_scene.py`: find the objects in a recording and assemble a clean room.
- `build_demo.py`, `view_demo.py`: an editable room, with furniture you can move.

The model weights some of these tools use are too large for the repository and are not included.

<p align="center"><img src="samples/depth_before_after.png" alt="Depth from the kit: before, now, and 46 frames fused"></p>

## Feedback

Use TestFlight's feedback (shake the phone, or take a screenshot in the app), or open an issue here.

## Licence

Apache License 2.0, see [LICENSE](LICENSE). Copyright 2026 FLOWXR PTE. LTD. The licence covers the code, not
the Determ name and mark, which belong to Determ and are used here with permission. Inter is bundled under
the SIL Open Font License (`app/src/fonts/OFL.txt`).
