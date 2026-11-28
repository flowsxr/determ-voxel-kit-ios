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

4. Optional, for models with a photo texture. This is a much bigger install: about 1.3 GB of downloads and
   29 NVIDIA system packages on the kit, so that the builder can use the kit's graphics chip. Builds also take
   longer (see the log below). Without it you get the plain model from step 3.

   ```sh
   ./kit/install_texture.sh
   ```

Then open the app, tap **Find my kit**, and pick your kit. To see the live picture, the phone and the kit
must be on the same Wi-Fi network; the app offers the networks the kit can see and sends the password to
the kit over Bluetooth.

Good to know:

- Only one program can use the camera. While the agent runs, the vendor's Flowbit client is stopped.
- Recordings are kept on the kit in `/home/determtech/determ_scan/recordings`.
- To undo everything and put the vendor's client back: `./kit/uninstall.sh`. Recordings are kept.
- Anyone near the kit with the app can connect to it. Treat it as a development tool.

## How the phone, the kit and the cloud work together

```mermaid
flowchart LR
  subgraph Phone["iPhone: Determ Scan app"]
    P1["Find the kit, start and stop a recording"]
    P2["Live picture and playback"]
    P3["3D model viewer"]
  end
  subgraph Kit["Voxel kit: Jetson Xavier NX and Orbbec Femto Bolt"]
    K1["Agent: camera, recordings, Wi-Fi"]
    K2[("Recording, about 1.1 GB a minute")]
    K3["Builder: camera path, fusion, gap closing, texture"]
    K4[("mesh.bin and model.glb, 7 to 8 MB each")]
    K5["Cloud pack: surface, camera path, stills used. 141 MB"]
  end
  subgraph Cloud["Cloud: runs only while a job is running"]
    C1[("Storage")]
    C2["GPU worker on RunPod: paints an 8192 texture"]
  end
  P1 -- "Bluetooth: commands and status" --> K1
  K1 -- "Wi-Fi: live picture, playback" --> P2
  K1 --> K2 --> K3 --> K4
  K4 -- "Wi-Fi" --> P3
  K3 -.-> K5
  K5 -. "upload from the kit" .-> C1
  C1 -.-> C2
  C2 -. "model.glb, 11.5 MB" .-> C1
```

Solid lines are in the app today. Dotted lines work, but were run by hand: the app does not start them yet.

1. **Phone to kit.** The app finds the kit over Bluetooth and sends it commands: join this Wi-Fi, start
   recording, stop, build a model. Bluetooth carries only commands and status. Pictures and models are too big
   for it, so the kit serves those over Wi-Fi from a small web server.
2. **Recording.** The kit saves depth frames, colour stills and motion data to its own disk. A minute is about
   1.1 GB. Nothing leaves the kit.
3. **Building, on the kit.** When you tap **Make 3D model** the kit works out where the camera was for each
   frame, fuses the depth into one surface, closes the gaps in floors, ceilings and walls, and (with the
   texture install) paints the surface from the colour stills. The phone shows progress and can cancel.
4. **Viewing.** The phone downloads the finished model from the kit and draws it. It asks for the textured
   model first and falls back to the plain one.
5. **Cloud, when wanted.** The kit can gather a "cloud pack": the surface it built, the camera path, and only
   the stills it used. For a one minute scan that is 141 MB instead of 733 MB. A GPU worker that exists only
   while a job runs paints a sharper texture from the pack and puts the model back in storage.

| Piece | State |
|---|---|
| App, agent, recording, playback | In the TestFlight build |
| Plain model built on the kit | In the TestFlight build |
| Gap closing, photo texture, textured viewer, cloud pack | In this repository with tests. Run on a kit from a test folder. Not in the TestFlight build, and `kit/install.sh` has not been used to put it on a kit yet |
| Cloud texture worker | Ran once end to end on RunPod Serverless. No upload button in the app |
| determ.flowsxr.com, a place to browse uploaded models | Planned, not started |

## What we tried, in order

This is the working log. We kept the dead ends in, because most of what we learned came from them. All figures
are from one recording unless it says otherwise: a 51 second walk round a bedroom, 507 stills, about 730 MB.

### 1. Build the model on the kit instead of on a server

The first design sent every recording to an AWS machine. At 1.1 GB a minute, over a phone hotspot, that is all
mobile data. So we moved the build onto the kit, where only the finished model ever needs to leave.

- A 15 second recording builds in 29 seconds. The 51 second walk builds in 110 seconds.
- The model is 400,000 triangles and about 8 MB, with one colour per triangle corner.
- The camera path the kit works out agrees with our slower Mac pipeline to 5 cm (median).

### 2. Why a phone scan looked so much better

A quick Scaniverse scan on an iPhone looked far more detailed than ours. We opened its file to see why.

| | Scaniverse | Our kit model |
|---|---|---|
| Triangles | 134,528 | 400,000 |
| Colour | one 8192 x 8192 photo wrapped over the surface | one colour per triangle corner |
| File | 14.9 MB, about 8 MB of it the photo | 8.1 MB |

Its shape is coarser than ours. The detail is a photograph laid over the surface. The kit's colour stills are
3840 x 2160, so we had the material to do the same.

### 3. Photo texture on the kit's graphics chip

We already had a Mac script that paints a surface from the stills. We tried it on the kit.

- It needs torch, and the kit ships without NVIDIA's CUDA libraries. Getting them is 1.3 GB of downloads and
  29 system packages.
- The texture layout library we used on the Mac (xatlas) would not build on the kit. Open3D has its own, which
  the kit already had, so we switched to that.
- Light settings (184 stills, 4096 texture): 4.6 minutes for the whole build.
- Full settings (507 stills, 8192 texture): 16.6 minutes, after two failed attempts that ran out of memory. The
  kit has under 7 GB for everything.

Three versions (kit light, kit full, Mac pipeline) looked about the same side by side. That told us the kit's
own camera path is good enough to paint from, and that the kit should stop at 4096.

### 4. A Gaussian splat in the cloud (rejected)

We wanted a "realistic" version from a cloud GPU, and did not want a server running all the time. RunPod
Serverless starts a worker when a job arrives and stops it afterwards.

- The plumbing worked: pack up, train, result back. 30,000 training steps on an RTX 4090 took 11 minutes and
  cost about 25 US cents.
- The first start took 4.4 minutes, nearly all of it downloading a 13.6 GB image. Later starts took about 25
  seconds.
- The result was unusable. Only 59% of the splat's points lay within 3 cm of a real surface, and 11% floated
  more than 10 cm from anything.

A splat reproduces the photos from where they were taken. It needs many views of every spot from different
angles, and one quick pass past plain white walls does not give it that. For WebXR and games we need a solid
surface, so we dropped splats and kept the on-demand worker.

### 5. Measuring against Scaniverse, same room

The Scaniverse scan turned out to be the same bedroom, so we could compare directly.

| | Scaniverse | Kit |
|---|---|---|
| Surface | 72.8 m2 | 54.0 m2 |
| Share in one connected piece | 99.3% | 67% |
| Walls and sides | 47.4 m2 | 40.5 m2 |
| Floor and tops of things | 11.2 m2 | 6.3 m2 |
| Ceiling | 14.2 m2 | 7.2 m2 |

Two guesses we made here were wrong, and measuring showed it:

- We thought the builder was throwing away depth beyond 4.5 m. The camera returns almost nothing past 4 m in
  this recording (0.1% of readings), so there was nothing to throw away.
- We thought deleting small loose pieces was costing surface. It costs about 1 m2.

The real gap: the depth camera gets no reading for about half the floor and half the ceiling, and nothing in
our builder closed those holes or joined the fragments.

### 6. Closing the gaps

First attempt: rebuild the whole surface through the measured points (Poisson reconstruction). Open3D's version
aborted the process on this data every time, so we could not build on it.

What we did instead (`kit/agent/mesh/surface.py`):

1. Find the big flat surfaces in the fused model.
2. On each, mark what is missing. For walls, gaps up to 60 cm between measured parts. For the floor and the
   ceiling, everything inside the outline of the room.
3. Leave open any spot a camera looked through to something behind it. That keeps doorways and windows open.
4. Fuse the patches into the same volume as the real depth, each counted once, so real measurements win
   wherever both exist. One connected surface comes out.
5. Press the flat parts flat, which removes the depth camera's ripple.

| | Scaniverse | Kit before | Kit after |
|---|---|---|---|
| Surface | 72.8 m2 | 54.0 m2 | 81.3 m2 |
| Share in one connected piece | 99.3% | 67% | 98.9% |
| Gaps closed | | | 27.3 m2 in 9 flat surfaces |

<p align="center"><img src="docs/img/kit-before-after.jpg" alt="The bedroom model before gap closing, after it on the kit, and with the cloud texture"></p>

### 7. Better painting

Changes to the texture step (`kit/agent/mesh/texture.py`), each for a fault we saw in a render:

- A still's view of a spot is now checked against the finished surface, not against that frame's depth image.
  Before, the patched areas had no depth reading and so never got photo colour.
- The stills are gone through twice. The second time, a colour far from what the stills agreed on counts for
  little. This reduces a fault where something the depth camera cannot see (a black chair) gets painted onto
  the wall behind it. It reduces it; it does not remove it.
- Spots no still saw keep the colour the fusion gave them. They used to be filled with blocky averages.
- One brightness gain for the whole texture, because the kit's stills come out dim.

Two tests we wrote for this caught real faults: perfectly plain stills were given no weight at all, and the
brightness gain could push one colour channel past white and shift the colours.

Time on the kit for the 51 second recording is now about 11 minutes: camera path and fusion 2 minutes, gap
closing 1, thinning and texture layout nearly 4, painting nearly 4. That is too slow and is the next thing to
fix on the kit.

### 8. A sharper texture from the cloud

Painting an 8192 texture needs about 5 GB, which the kit does not have. So the kit builds the surface and a
bigger machine paints it.

- The kit writes the cloud pack and uploads it itself: 141 MB.
- A RunPod worker painted the 8192 texture in 161 seconds, about 6 US cents.
- Getting the worker to start took longer than the job. We used a stock image and installed our libraries at
  start-up, which broke twice on package conflicts, and workers kept serving an old start command for minutes
  after each change. The real version should be its own image with everything baked in.

Code: `kit/agent/mesh/pack.py`, `cloud/texture_worker/handler.py`.

### 9. Depth from the photos, to fill what the depth camera misses

The holes that are not flat (a dark duvet, a black chair) cannot be patched with planes. We tried a model that
predicts depth from a single photo, Apple's Depth Pro 2, on a rented GPU (`kit/spike/depth_model_spike.py`).

- Used as given, its depth is 24 cm off (median), and off by a different factor in every still.
- After one scale correction per still: 3 cm off where the depth camera has readings, but 8 to 11 cm off inside
  the holes, which is where we need it. Walls come out slightly tilted, and a scale cannot fix that.
- Fused in, it gives floor and ceiling areas close to Scaniverse's, but doubles some walls about 20 cm apart.
  Adding the flat patches on top makes it worse, because the two floors sit at different heights.

<p align="center"><img src="docs/img/depth-from-photos.jpg" alt="Six models of the same room: Scaniverse, the kit now, depth camera only, and three ways of adding depth predicted from photos"></p>

Not good enough to fuse as it is, and its weights are for research use only, so it could not ship in this
repository anyway. A second try should use a model with a permissive licence, fit each still to the measured
surface by more than a scale, and fuse it at a lower weight. The flat patches stay.

## Where it stands against Scaniverse

Closer than it was, not equal.

- **Coverage and one-piece surface:** now on a par, on this room.
- **Texture:** theirs is brighter and crisper, even against our 8192 version.
- **Things the depth camera cannot measure:** the black chair is in their scan and missing from ours. Where a
  big part of the bed has no depth, we show the filled-in floor through the gap; they show a hole.
- **Speed:** theirs builds while you scan. Ours takes about 11 minutes afterwards on the kit.

A recent iPhone gives an app the camera path, depth that includes dark objects, and well processed photos for
free. That is a large part of why a phone scan looks good, and it is why the phone and the kit may work better
together than apart (see below).

## What Determ's own software does

From the six pages of Determ's v1.5 developer documentation we read (not all of it):

| | Determ's software | This project |
|---|---|---|
| Camera | Mounted and calibrated, wired to a switch | Carried by hand, no markers |
| Computer | A PC with an RTX 3060 or better and a screen | None. The kit does the work |
| Control | Desktop app | Phone app |
| Output | A live, fused point cloud; saved frames and video | A triangle mesh, and a photo-textured model |
| Strengths | Live at close to 30 frames a second, several cameras at once, optional object segmentation | A finished model of a place, built on the device |

Their product shows what is happening in a space right now. This one makes a copy of a place to use somewhere
else. The pages we read do not mention meshes, textures, a phone app or export formats.

## Where this could be useful

Ten uses we listed, best fit first. The first three need nothing that is not already built.

1. WebXR walkthroughs of real places: showrooms, galleries, event spaces.
2. Venue models for indoor navigation, where correct geometry matters more than looks.
3. Renovation and fit-out: a room you can measure and plan in.
4. Property listings. Needs the texture gap closed first.
5. Game and simulation levels made from real rooms.
6. Insurance and damage records, taken on site with no connection.
7. Construction progress, scanning the same space each week. Needs scans that line up with each other.
8. Facilities surveys: where the equipment is in a plant room or shop floor.
9. Test environments for robots and drones, where true scale matters most.
10. Heritage and site records, where the data should stay on the device.

Our own view of it: for a one-off scan of a room, a person with a recent iPhone gets a better looking result
for free. So the kit is not worth selling as a scanner you carry around. It is worth something where a phone
in a hand is the wrong tool.

**What the kit has that a phone does not**

- It works with nobody holding it: its own computer, our code, one cable for power and network.
- Several kits can be synchronised into one live scene. Determ's software already does that.
- The data never has to leave the site.

**Uses that follow from that**

- A space that scans itself on a schedule and reports what changed.
- A live 3D view of people and things moving, drawn on top of a clean textured model of the empty space.
- Capture from several sides at once.
- Mounted on a cart or a robot, mapping as it moves.
- Sites where phones are not allowed.

**Kit and iPhone together**

- Clip the phone to the kit and scan with both. The phone gives the camera path, bright photos and depth on
  dark objects; the kit gives denser depth and does the processing. This is the cheapest test, and it goes
  straight at the weaknesses in the log above.
- Kit fixed in a corner, phone in the hand. The kit can see where the phone is, so the phone's scan does not
  drift, and the phone fills in what the kit cannot see.
- The phone shows, in AR, what the kit sees from its side, including the parts you have not scanned yet.
- Point the phone at a real object and tag it. The kit knows where that object is in the room.
- Scan the room quickly with the kit and one important object closely with the phone, and place the object in
  the room model.

**Kit, iPhone and a laptop**

- The laptop does the cloud's job with no internet: scan on site and leave with a finished model.
- The kit captures a scene live, the laptop renders it in Unity (Determ ships a plugin), and the phone acts as
  a hand-held camera moving through it.
- Remote help: someone far away walks through the live 3D room and draws on it, and the drawing shows up in AR
  on the phone of the person standing there.
- A game set in the scanned room, with the kit tracking the players.
- Record phone and kit together and use the kit's measured depth to train a depth model for the phone.

None of the combinations above has been built or tested. They are where we think the kit earns its place.

## What is in this repository

| Folder | What it is |
|---|---|
| `app/` | The iPhone app: React and TypeScript, wrapped with Capacitor. |
| `kit/` | The agent that runs on the kit (Python), its installers and its tests. The model builder is in `kit/agent/mesh/`. |
| `kit/spike/` | Throwaway test scripts from the log above, kept for their results. Not product code. |
| `cloud/` | The cloud texture worker, and the earlier splat test. |
| `docs/img/` | The pictures used on this page. |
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
python3 -m pytest kit/tests      # needs pytest; some tests also need numpy, Open3D, Pillow and torch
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
