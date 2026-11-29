# <img src="docs/design/brand/app-icon-1024.png" width="32" alt="" align="absmiddle"> Determ Scan

An iPhone app for the [Determ](https://determtech.com) Voxel kit, a handheld depth camera. Find the kit over
Bluetooth, see its colour, depth or live 3D view, record while you walk around a space, play recordings back,
and build a 3D model of a recording on the kit itself.

**Get the app:** <https://testflight.apple.com/join/kRvvuggp> (TestFlight, iPhone, iOS 15 or later).
No kit? Tap **Try without a kit** on the first screen.

## Set up the kit

You need a Determ Voxel dev kit (Jetson Xavier NX with an Orbbec Femto Bolt, vendor software as shipped) and,
once, a Mac to install the kit's half of the app.

1. Connect the kit to the Mac by Ethernet and power it on. It answers at `192.168.2.2`; for another address,
   prefix the commands with `KIT_HOST=<address>`.
2. Install everything the app needs:

   ```sh
   git clone https://github.com/flowsxr/determ-voxel-kit-ios.git
   cd determ-voxel-kit-ios
   ./kit/install.sh
   ```

   This checks the kit has the vendor software the agent relies on, copies `kit/agent` to `/opt/determ-agent`,
   runs it as the `determ-agent` service and waits until the kit shows up over Bluetooth. It then adds 3D model
   building (about 150 MB; the kit must be online, otherwise it says so and you can run it again later).
   Run it again at any time to update.
3. Optional: `./kit/install.sh --texture` also adds photo-textured models (about 1.3 GB, adds CUDA packages).
   `./kit/install.sh --no-models` installs the agent only.

Open the app, tap **Find my kit** and pick your kit. For the live picture the phone and kit must share a Wi-Fi
network; the app sends the network password to the kit over Bluetooth.

- While the app uses the camera, the vendor's Flowbit client is stopped. Only one program can use the camera.
- Recordings are kept on the kit in `/home/determtech/determ_scan/recordings`.
- `./kit/uninstall.sh` removes the agent and restores Flowbit. Recordings are kept.
- If the kit's Bluetooth adapter drops out, the agent reloads its driver after 30 seconds. If the app still
  finds no kit, restart the kit.
- Anyone near the kit with the app can connect to it. Treat it as a development tool.

## How it works

```mermaid
flowchart LR
  subgraph Phone["iPhone app"]
    P1["Find kit, record"]
    P2["Live view, playback"]
    P3["3D model viewer"]
  end
  subgraph Kit["Voxel kit"]
    K1["Agent: camera, recordings, Wi-Fi"]
    K2[("Recording, ~1.1 GB/min")]
    K3["Builder: camera path, fusion, gap closing, texture"]
    K4[("model.glb, ~8 MB")]
  end
  subgraph Cloud["Cloud, on demand"]
    C1["GPU worker: 8192 texture"]
  end
  P1 -- "Bluetooth" --> K1
  K1 -- "Wi-Fi" --> P2
  K1 --> K2 --> K3 --> K4
  K4 -- "Wi-Fi" --> P3
  K3 -. "cloud pack, 141 MB" .-> C1
```

Bluetooth carries commands and status; pictures and models go over Wi-Fi from a small web server on the kit.
Recordings never leave the kit. The model is built on the kit, and a cloud GPU worker can optionally paint a
sharper texture. Dotted lines work but are not yet started from the app.

| Piece | State |
|---|---|
| App, agent, recording, playback, plain model on the kit | In the TestFlight build |
| Gap closing, photo texture, textured viewer, cloud pack | In this repository with tests, not yet in the TestFlight build |
| Cloud texture worker | Ran end to end on RunPod Serverless, no button in the app |

## Results

Measured on one 51 second walk round a bedroom (507 stills, about 730 MB), against a Scaniverse iPhone scan of
the same room.

| | Scaniverse | Kit before | Kit now |
|---|---|---|---|
| Surface | 72.8 m² | 54.0 m² | 81.3 m² |
| Share in one connected piece | 99.3% | 67% | 98.9% |
| Build time | live | 110 s | about 11 min on the kit |

<p align="center"><img src="docs/img/kit-before-after.jpg" alt="The bedroom model before gap closing, after it on the kit, and with the cloud texture"></p>

What we learned, in short:

- **Build on the kit, not a server.** At 1.1 GB a minute, uploading recordings is not practical. The kit's own
  camera path agrees with the slower Mac pipeline to 5 cm (median).
- **The phone scan's detail is a photo, not geometry.** Scaniverse uses fewer triangles than we do and wraps
  one 8192 x 8192 photo over them, so we added photo texturing from the kit's 3840 x 2160 stills.
- **Gaussian splats were rejected.** Training worked on a RunPod GPU (11 min, about 25 US cents), but only 59%
  of points lay within 3 cm of a real surface. XR and games need a solid mesh.
- **Gap closing** (`kit/agent/mesh/surface.py`) finds large flat surfaces, fills the holes the depth camera
  left in floors, ceilings and walls, keeps doorways and windows open, and fuses the patches so measured depth
  wins.
- **Texturing** (`kit/agent/mesh/texture.py`) checks each still against the finished surface, down-weights
  outlier colours, and applies one brightness gain. A cloud worker (`cloud/texture_worker/`) paints an 8192
  texture in 161 s for about 6 US cents.
- **Depth from photos** (Apple Depth Pro 2) filled floors and ceilings but doubled some walls 20 cm apart, and
  its licence is research-only. Not used.

<p align="center"><img src="docs/img/depth-from-photos.jpg" alt="Six models of the same room: Scaniverse, the kit now, depth camera only, and three ways of adding depth predicted from photos"></p>

Still behind Scaniverse on texture brightness and sharpness, on dark objects the depth camera cannot measure,
and on speed. The kit's advantages are elsewhere: it runs with nobody holding it, several kits can be
synchronised, and data never has to leave the site. Pairing the kit with an iPhone (phone for camera path and
photos, kit for dense depth and processing) is the next thing worth testing.

## Repository

| Folder | Contents |
|---|---|
| `app/` | iPhone app: React and TypeScript, wrapped with Capacitor |
| `kit/` | Agent that runs on the kit (Python), installers and tests. Model builder in `kit/agent/mesh/` |
| `kit/spike/` | One-off experiments kept for their results |
| `cloud/` | Cloud texture worker and the earlier splat test |
| `tools/` | Mac tools: live viewers, reconstruction, texturing, room editing |
| `docs/` | Design brief and brand assets, specs, plans, images |

```sh
# App
cd app && npm install
npm run dev     # desktop browser with a pretend kit
npm test
npm run ios     # build and install on a connected iPhone (set TEAM to your Apple team id)

# Kit agent tests (some need numpy, Open3D, Pillow and torch)
python3 -m pytest kit/tests

# Mac tools, run from the repository root; each file's header explains its options
python3 tools/voxel_viewer.py
```

Model weights used by some Mac tools are too large for the repository and are not included.

## Licence

Apache License 2.0, see [LICENSE](LICENSE). Copyright 2026 FLOWXR PTE. LTD. The licence covers the code, not
the Determ name and mark, which belong to Determ and are used here with permission. Inter is bundled under the
SIL Open Font License (`app/src/fonts/OFL.txt`).
