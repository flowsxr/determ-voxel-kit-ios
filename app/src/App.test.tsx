import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import App from './App'
import { FakeKit } from './kit/FakeKit'
import { KitError, type FoundKit } from './kit/KitLink'
import { saveKit } from './store'

const flush = () => act(async () => { await Promise.resolve(); await Promise.resolve() })

async function onKitScreen(kit = new FakeKit()) {
  saveKit({ id: 'fake-1', name: 'Determ-5992e0' })
  render(<App kit={kit} />)
  await screen.findByRole('button', { name: 'Record' })
  return kit
}

describe('Find kit', () => {
  it('offers a demo only where the app says so, and a way out of it', () => {
    const onDemo = vi.fn()
    const first = render(<App kit={new FakeKit()} />)
    expect(screen.queryByRole('button', { name: 'Try without a kit' })).toBeNull()
    first.unmount()
    const offer = render(<App kit={new FakeKit()} demo="offer" onDemo={onDemo} />)
    fireEvent.click(screen.getByRole('button', { name: 'Try without a kit' }))
    expect(onDemo).toHaveBeenLastCalledWith(true)
    offer.unmount()
    render(<App kit={new FakeKit()} demo="on" onDemo={onDemo} />)
    fireEvent.click(screen.getByRole('button', { name: 'Leave the demo' }))
    expect(onDemo).toHaveBeenLastCalledWith(false)
  })

  it('lists found kits strongest signal first and connects on tap', async () => {
    const kit = new FakeKit()
    kit.scan = async (onFound: (k: FoundKit) => void) => {
      onFound({ id: 'far', name: 'Determ-aaaaaa', rssi: -90 })
      onFound({ id: 'near', name: 'Determ-bbbbbb', rssi: -50 })
      onFound({ id: 'far', name: 'Determ-aaaaaa', rssi: -88 })       // the same kit seen again
      return () => {}
    }
    const connect = vi.spyOn(kit, 'connect')
    render(<App kit={kit} />)
    fireEvent.click(screen.getByRole('button', { name: 'Find my kit' }))
    const rows = await screen.findAllByRole('button', { name: /^Determ-/ })
    expect(rows.map((r) => r.textContent)).toEqual([expect.stringContaining('Determ-bbbbbb'), expect.stringContaining('Determ-aaaaaa')])
    fireEvent.click(rows[0])
    await waitFor(() => expect(connect).toHaveBeenCalledWith('near'))
    await screen.findByRole('button', { name: 'Record' })
  })

  it('says so when nothing turns up in 10 seconds', async () => {
    vi.useFakeTimers()
    try {
      const kit = new FakeKit()
      kit.scan = async () => () => {}
      render(<App kit={kit} />)
      fireEvent.click(screen.getByRole('button', { name: 'Find my kit' }))
      await flush()
      expect(screen.queryByText('No kit found. Is it powered on?')).toBeNull()
      await act(async () => { vi.advanceTimersByTime(10_000) })
      expect(screen.getByText('No kit found. Is it powered on?')).toBeInTheDocument()
    } finally { vi.useRealTimers() }
  })

  it('shows why when Bluetooth cannot scan', async () => {
    const kit = new FakeKit()
    kit.scan = async () => { throw new KitError('Bluetooth is off. Turn it on in Settings.') }
    render(<App kit={kit} />)
    fireEvent.click(screen.getByRole('button', { name: 'Find my kit' }))
    expect(await screen.findByText('Bluetooth is off. Turn it on in Settings.')).toBeInTheDocument()
  })

  it('shows why when connecting fails and stays on the list', async () => {
    const kit = new FakeKit()
    kit.connect = async () => { throw new KitError('Could not connect to the kit.') }
    render(<App kit={kit} />)
    fireEvent.click(screen.getByRole('button', { name: 'Find my kit' }))
    fireEvent.click(await screen.findByRole('button', { name: /^Determ-5992e0/ }))
    expect(await screen.findByText('Could not connect to the kit.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Record' })).toBeNull()
  })
})

describe('Depth view', () => {
  it('switches the preview between the camera picture and the depth picture', async () => {
    const kit = await onKitScreen()
    act(() => kit.setIp('172.20.10.3'))
    expect(screen.getByRole('button', { name: 'Colour' })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Depth' }))
    const img = screen.getByAltText('Live depth view from the kit')
    expect(img).toHaveAttribute('src', expect.stringContaining('http://172.20.10.3:8770/depth.mjpg'))
    expect(img).toHaveClass('flipped')
    expect(screen.getByText('Near is warm, far is cool. Black means no reading.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Colour' }))
    expect(screen.getByAltText('Live view from the kit')).toHaveAttribute('src', expect.stringContaining('/preview.mjpg'))
  })
})

describe('Watching a recording', () => {
  async function withOneRecording() {
    const kit = await onKitScreen()
    fireEvent.click(screen.getByRole('button', { name: 'Record' }))
    await screen.findByRole('button', { name: 'Stop' })
    act(() => kit.advance(12))
    const name = (await new Promise<string>((ok) => { const off = kit.onStatus((s) => { if (s.rec) { off(); ok(s.rec.name) } }); kit.advance(0) }))
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await screen.findByText('12 s')
    return { kit, name }
  }

  it('plays the recording from the kit, turned the right way up, and closes again', async () => {
    const { kit, name } = await withOneRecording()
    act(() => kit.setIp('172.20.10.3'))
    fireEvent.click(screen.getByRole('button', { name: `Play ${name}` }))
    const img = screen.getByAltText('Recording playback')
    expect(img).toHaveAttribute('src', expect.stringContaining(`http://172.20.10.3:8770/rec/${name}/play.mjpg`))
    expect(img).toHaveClass('flipped')
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByAltText('Recording playback')).toBeNull()
  })

  it('has a seek bar: dragging shows the picture at that point, and Play carries on from there', async () => {
    const { kit, name } = await withOneRecording()                 // 12 s, so about 120 pictures at 10 a second
    act(() => kit.setIp('172.20.10.3'))
    fireEvent.click(screen.getByRole('button', { name: `Play ${name}` }))
    const src = () => screen.getByAltText('Recording playback').getAttribute('src')!
    const bar = screen.getByLabelText('Position')
    expect(bar).toHaveAttribute('max', '119')
    expect(src()).toContain('from=0')
    expect(screen.getByRole('button', { name: 'Pause' })).toBeInTheDocument()     // it starts playing

    fireEvent.change(bar, { target: { value: '70' } })
    await waitFor(() => expect(src()).toContain('from=70&count=1'))               // one still picture while seeking
    expect(screen.getByText('0:07 / 0:12')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Play' }))
    expect(src()).toContain('from=70')
    expect(src()).not.toContain('count=')
    fireEvent.click(screen.getByRole('button', { name: 'Pause' }))
    await waitFor(() => expect(src()).toContain('count=1'))
  })

  it('uses the kit\'s own count of pictures when it can get it', async () => {
    const realFetch = globalThis.fetch
    globalThis.fetch = vi.fn(async () => new Response(JSON.stringify({ stills: 200, rate: 10 }))) as typeof fetch
    try {
      const { kit, name } = await withOneRecording()
      act(() => kit.setIp('172.20.10.3'))
      fireEvent.click(screen.getByRole('button', { name: `Play ${name}` }))
      await waitFor(() => expect(screen.getByLabelText('Position')).toHaveAttribute('max', '199'))
    } finally { globalThis.fetch = realFetch }
  })

  it('explains that playback needs shared Wi-Fi when the kit has no address', async () => {
    const { name } = await withOneRecording()
    fireEvent.click(screen.getByRole('button', { name: `Play ${name}` }))
    expect(screen.getByText('Playback needs the kit on the same Wi-Fi as this phone.')).toBeInTheDocument()
    expect(screen.queryByAltText('Recording playback')).toBeNull()
  })
})

describe('3D model of a recording, built on the kit', () => {
  async function withOneRecording() {
    const kit = await onKitScreen()
    fireEvent.click(screen.getByRole('button', { name: 'Record' }))
    await screen.findByRole('button', { name: 'Stop' })
    act(() => kit.advance(12))
    const name = (await new Promise<string>((ok) => { const off = kit.onStatus((s) => { if (s.rec) { off(); ok(s.rec.name) } }); kit.advance(0) }))
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await screen.findByText('12 s')
    return { kit, name }
  }

  it('asks the kit to build it, shows how far it has got, and offers to view it when done', async () => {
    const { kit, name } = await withOneRecording()
    const build = vi.spyOn(kit, 'meshBuild')
    fireEvent.click(screen.getByRole('button', { name: `Make 3D model of ${name}` }))
    await waitFor(() => expect(build).toHaveBeenCalledWith(name))
    expect(await screen.findByText('Starting')).toBeInTheDocument()
    act(() => kit.meshProgress(62, 'Building the surface'))
    expect(screen.getByText('62%')).toBeInTheDocument()
    expect(screen.getByText('Building the surface')).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '62')
    act(() => kit.meshDone())
    expect(await screen.findByRole('button', { name: `View 3D model of ${name}` })).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('a build can be cancelled', async () => {
    const { kit, name } = await withOneRecording()
    const cancel = vi.spyOn(kit, 'meshCancel')
    fireEvent.click(screen.getByRole('button', { name: `Make 3D model of ${name}` }))
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(cancel).toHaveBeenCalled())
    expect(await screen.findByRole('button', { name: `Make 3D model of ${name}` })).toBeInTheDocument()
  })

  it('shows the kit\'s words when a build fails or is refused', async () => {
    const { kit, name } = await withOneRecording()
    fireEvent.click(screen.getByRole('button', { name: `Make 3D model of ${name}` }))
    await screen.findByText('Starting')
    act(() => kit.meshDone('this recording is too short to build a model from'))
    expect(await screen.findByText('this recording is too short to build a model from')).toBeInTheDocument()
    kit.meshBuild = async () => { throw new KitError('3D models are not set up on this kit') }
    fireEvent.click(screen.getByRole('button', { name: `Make 3D model of ${name}` }))
    expect(await screen.findByText('3D models are not set up on this kit')).toBeInTheDocument()
  })

  it('opens the model, and says what it needs when the kit cannot be reached', async () => {
    const { kit, name } = await withOneRecording()
    fireEvent.click(screen.getByRole('button', { name: `Make 3D model of ${name}` }))
    await screen.findByText('Starting')
    act(() => kit.meshDone())
    fireEvent.click(await screen.findByRole('button', { name: `View 3D model of ${name}` }))
    const dialog = screen.getByRole('dialog', { name: '3D model' })
    expect(dialog).toHaveTextContent('The 3D model needs the kit on the same Wi-Fi as this phone.')
    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog', { name: '3D model' })).toBeNull()
  })

  it('downloads the model from the kit when it can', async () => {
    const asked: string[] = []
    const realFetch = globalThis.fetch
    globalThis.fetch = vi.fn(async (url: RequestInfo | URL) => { asked.push(String(url)); throw new Error('no kit in tests') }) as typeof fetch
    try {
      const { kit, name } = await withOneRecording()
      act(() => kit.setIp('172.20.10.3'))
      fireEvent.click(screen.getByRole('button', { name: `Make 3D model of ${name}` }))
      await screen.findByText('Starting')
      act(() => kit.meshDone())
      fireEvent.click(await screen.findByRole('button', { name: `View 3D model of ${name}` }))
      await waitFor(() => expect(asked).toContain(`http://172.20.10.3:8770/rec/${name}/mesh.bin`))
      expect(await screen.findByText('The 3D model needs the kit on the same Wi-Fi as this phone.')).toBeInTheDocument()
    } finally { globalThis.fetch = realFetch }
  })
})

describe('3D view and camera settings', () => {
  it('the 3D mode asks the kit for calibration and depth, and offers reset, range and point size', async () => {
    const fetched: string[] = []
    const realFetch = globalThis.fetch
    globalThis.fetch = vi.fn(async (url: RequestInfo | URL) => { fetched.push(String(url)); throw new Error('no kit in tests') }) as typeof fetch
    try {
      const kit = await onKitScreen()
      act(() => kit.setIp('172.20.10.3'))
      fireEvent.click(screen.getByRole('button', { name: '3D' }))
      await waitFor(() => expect(fetched.some((u) => u.startsWith('http://172.20.10.3:8770/calib.json'))).toBe(true))
      expect(screen.getByRole('button', { name: 'Reset view' })).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: 'Preview settings' }))
      expect(screen.getByLabelText(/^Range/)).toHaveValue('4')
      expect(screen.getByLabelText(/^Point size/)).toBeInTheDocument()
      fireEvent.change(screen.getByLabelText(/^Range/), { target: { value: '2.5' } })
      expect(screen.getByText('2.5 m')).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: 'Done' }))
      expect(screen.queryByLabelText(/^Range/)).toBeNull()
      expect(await screen.findByText('3D view needs the kit on the same Wi-Fi as this phone')).toBeInTheDocument()
    } finally { globalThis.fetch = realFetch }
  })

  it('3D sliders are not offered for the colour and depth pictures', async () => {
    await onKitScreen()
    fireEvent.click(screen.getByRole('button', { name: 'Preview settings' }))
    expect(screen.getByRole('radio', { name: 'Auto' })).toBeInTheDocument()
    expect(screen.queryByLabelText(/^Range/)).toBeNull()
    expect(screen.queryByLabelText(/^Point size/)).toBeNull()
  })

  it('exposure shows what the kit reports and changes it on the kit', async () => {
    const kit = await onKitScreen()
    const set = vi.spyOn(kit, 'setExposure')
    fireEvent.click(screen.getByRole('button', { name: 'Preview settings' }))
    expect(screen.getByRole('radio', { name: 'Auto' })).toBeChecked()
    fireEvent.click(screen.getByRole('radio', { name: '5 ms' }))
    await waitFor(() => expect(set).toHaveBeenCalledWith('5'))
    await waitFor(() => expect(screen.getByRole('radio', { name: '5 ms' })).toBeChecked())
  })

  it('a refused exposure change shows the kit\'s reason', async () => {
    const kit = await onKitScreen()
    kit.setExposure = async () => { throw new KitError('the camera is not ready') }
    fireEvent.click(screen.getByRole('button', { name: 'Preview settings' }))
    fireEvent.click(screen.getByRole('radio', { name: '10 ms' }))
    expect(await screen.findByText('the camera is not ready')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Auto' })).toBeChecked()
  })
})

describe('tilt', () => {
  it('sits on the preview, not in a tile of its own', async () => {
    await onKitScreen()
    const preview = screen.getByRole('region', { name: 'Live preview' })
    expect(preview.querySelector('.tilt')).not.toBeNull()
    expect(document.querySelectorAll('.tilt').length).toBe(1)
    expect(document.querySelector('.tile.tilt')).toBeNull()
  })
})

describe('review fixes', () => {
  it('a recording the kit ends by itself appears in the list', async () => {
    const kit = await onKitScreen()
    fireEvent.click(screen.getByRole('button', { name: 'Record' }))
    await screen.findByRole('button', { name: 'Stop' })
    act(() => kit.advance(12))
    act(() => kit.kitStops("Recording stopped: the kit's disk is full."))
    expect(await screen.findByText('12 s')).toBeInTheDocument()
    expect(screen.getByText("Recording stopped: the kit's disk is full.")).toBeInTheDocument()
  })

  it('Wi-Fi can be changed while the kit is already on a network', async () => {
    const kit = await onKitScreen()                                  // on "Studio"
    expect(screen.queryByText('Connect the kit to Wi-Fi')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Kit Wi-Fi: Studio. Change' }))
    expect(screen.getByText('Connect the kit to Wi-Fi')).toBeInTheDocument()
    const join = vi.spyOn(kit, 'wifiJoin')
    fireEvent.click(await screen.findByRole('button', { name: 'Join Cafe_Guest, no password' }))
    await waitFor(() => expect(join).toHaveBeenCalledWith('Cafe_Guest', undefined))
    await waitFor(() => expect(screen.queryByText('Connect the kit to Wi-Fi')).toBeNull())     // joined: the form goes away again
    expect(screen.getByRole('button', { name: 'Kit Wi-Fi: Cafe_Guest. Change' })).toBeInTheDocument()
  })

  it('the "trying to join" notice gives way to a plain failure when the kit gives up', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const kit = await onKitScreen()
      act(() => kit.setOnline(false))
      kit.wifiJoin = async () => false
      fireEvent.click(await screen.findByRole('button', { name: 'Join Studio, saved on the kit' }))
      expect(await screen.findByText('The kit is trying to join Studio')).toBeInTheDocument()
      await act(async () => { await vi.advanceTimersByTimeAsync(200_000) })
      expect(screen.queryByText('The kit is trying to join Studio')).toBeNull()
      expect(screen.getByText(/The kit could not get onto Studio/)).toBeInTheDocument()
    } finally { vi.useRealTimers() }
  })

  it('a kit that could not be connected to from the list is let go, not retried behind the list', async () => {
    const kit = new FakeKit()
    kit.connect = async () => { throw new KitError('Could not pair with the kit. Accept the pairing request and try again.') }
    const let_go = vi.spyOn(kit, 'disconnect')
    render(<App kit={kit} />)
    fireEvent.click(screen.getByRole('button', { name: /Find my kit/ }))
    fireEvent.click(await screen.findByRole('button', { name: /Determ-5992e0/ }))
    expect(await screen.findByText('Could not pair with the kit. Accept the pairing request and try again.')).toBeInTheDocument()
    expect(let_go).toHaveBeenCalled()
  })
})

describe('a kit with no internet', () => {
  it('puts the Wi-Fi form above the preview, where it is seen without scrolling', async () => {
    const kit = await onKitScreen()
    act(() => kit.setOnline(false))
    const form = await screen.findByText('Connect the kit to Wi-Fi')
    const preview = screen.getByRole('region', { name: 'Live preview' })
    expect(form.compareDocumentPosition(preview) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })
})

describe('Determ branding', () => {
  it('shows the Determ mark on the first screen and on the kit screen', async () => {
    const first = render(<App kit={new FakeKit()} />)
    expect(screen.getByRole('img', { name: 'Determ' })).toBeInTheDocument()
    first.unmount()
    await onKitScreen()
    expect(screen.getByRole('img', { name: 'Determ' })).toBeInTheDocument()
  })
})

describe('App', () => {
  it('reconnects to the remembered kit on launch without showing Find kit', async () => {
    const kit = new FakeKit()
    const connect = vi.spyOn(kit, 'connect')
    await onKitScreen(kit)
    expect(connect).toHaveBeenCalledWith('fake-1')
    expect(screen.queryByRole('button', { name: 'Find my kit' })).toBeNull()
    expect(screen.getByText('Determ-5992e0')).toBeInTheDocument()
  })

  it('says why when the remembered kit cannot be reached, and keeps the way out', async () => {
    const kit = new FakeKit()
    kit.connect = async () => { throw new KitError('Could not connect to the kit.') }
    saveKit({ id: 'fake-1', name: 'Determ-5992e0' })
    render(<App kit={kit} />)
    expect(await screen.findByText('Could not connect to the kit. Trying again…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Use a different kit' })).toBeInTheDocument()
  })

  it('forgetting the kit disconnects and returns to Find kit', async () => {
    const kit = await onKitScreen()
    const disconnect = vi.spyOn(kit, 'disconnect')
    fireEvent.click(screen.getByRole('button', { name: 'Use a different kit' }))
    await screen.findByRole('button', { name: 'Find my kit' })
    expect(disconnect).toHaveBeenCalled()
    expect(localStorage.getItem('determ.kit')).toBeNull()
  })
})

describe('Wi-Fi form', () => {
  const offline = async () => { const kit = await onKitScreen(); act(() => kit.setOnline(false)); return kit }

  it('is shown only when the kit is offline', async () => {
    const kit = await onKitScreen()
    expect(screen.queryByText('Connect the kit to Wi-Fi')).toBeNull()
    act(() => kit.setOnline(false))
    expect(screen.getByText('Connect the kit to Wi-Fi')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Record' })).toBeEnabled()       // recording works without internet
  })

  it('is shown when the kit has internet through a cable but is not on Wi-Fi', async () => {
    const kit = await onKitScreen()
    act(() => kit.setWifi(null))
    expect(screen.getByText('Connect the kit to Wi-Fi')).toBeInTheDocument()
    expect(screen.getByText('Online')).toBeInTheDocument()
  })

  it('a network the kit remembers joins with one tap and no password', async () => {
    const kit = await offline()
    const join = vi.spyOn(kit, 'wifiJoin')
    fireEvent.click(await screen.findByRole('button', { name: 'Join Studio, saved on the kit' }))
    await waitFor(() => expect(join).toHaveBeenCalledWith('Studio', undefined))
    await waitFor(() => expect(screen.queryByText('Connect the kit to Wi-Fi')).toBeNull())
  })

  it('a new network asks only for its password', async () => {
    const kit = await offline()
    const join = vi.spyOn(kit, 'wifiJoin')
    fireEvent.click(await screen.findByRole('button', { name: 'Neighbours, needs a password' }))
    expect(screen.getByRole('button', { name: 'Join' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Password for Neighbours'), { target: { value: 'secret-pass' } })
    fireEvent.click(screen.getByRole('button', { name: 'Join' }))
    await waitFor(() => expect(join).toHaveBeenCalledWith('Neighbours', 'secret-pass'))
    await waitFor(() => expect(screen.queryByText('Connect the kit to Wi-Fi')).toBeNull())
  })

  it('a rejected join shows the kit\'s words and keeps the network chosen', async () => {
    await offline()
    fireEvent.click(await screen.findByRole('button', { name: 'Neighbours, needs a password' }))
    fireEvent.change(screen.getByLabelText('Password for Neighbours'), { target: { value: 'wrong' } })
    fireEvent.click(screen.getByRole('button', { name: 'Join' }))
    expect(await screen.findByText('wrong password')).toBeInTheDocument()
    expect(screen.getByLabelText('Password for Neighbours')).toBeInTheDocument()
  })

  it('a remembered network whose password changed asks for the new one', async () => {
    const kit = await offline()
    kit.wifiJoin = async () => { throw new KitError('the saved password no longer works: enter it again') }
    fireEvent.click(await screen.findByRole('button', { name: 'Join Studio, saved on the kit' }))
    expect(await screen.findByText('the saved password no longer works: enter it again')).toBeInTheDocument()
    expect(screen.getByLabelText('Password for Studio')).toBeInTheDocument()
  })

  it('when the network is not letting the kit on yet, it says the kit keeps trying and how to let it in', async () => {
    const kit = await offline()
    kit.wifiJoin = async () => false
    fireEvent.click(await screen.findByRole('button', { name: 'Join Studio, saved on the kit' }))
    expect(await screen.findByText('The kit is trying to join Studio')).toBeInTheDocument()
    expect(screen.getByText(/open Settings, then Personal Hotspot, and wait on that screen/)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()                 // this is guidance, not an error
    act(() => kit.setWifi('Studio'))
    expect(screen.queryByText('Connect the kit to Wi-Fi')).toBeNull()
  })

  it('networks that need a username are listed but cannot be chosen', async () => {
    await offline()
    expect(await screen.findByRole('button', { name: 'Campus, needs a username, not supported' })).toBeDisabled()
  })

  it('a network that is not listed can be typed in', async () => {
    const kit = await offline()
    const join = vi.spyOn(kit, 'wifiJoin')
    fireEvent.click(await screen.findByRole('button', { name: 'Other network' }))
    expect(screen.getByRole('button', { name: 'Join' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Network name'), { target: { value: 'My iPhone' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'secret-pass' } })
    fireEvent.click(screen.getByRole('button', { name: 'Join' }))
    await waitFor(() => expect(join).toHaveBeenCalledWith('My iPhone', 'secret-pass'))
  })

  it('when the kit cannot list networks, it says so and typing a name still works', async () => {
    const kit = new FakeKit()
    kit.wifiNetworks = async () => { throw new KitError('The kit did not answer') }
    await onKitScreen(kit)
    act(() => kit.setOnline(false))
    expect(await screen.findByText('The kit did not answer')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Other network' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Look again' })).toBeInTheDocument()
  })
})

describe('Kit screen', () => {
  it('Record starts, and the button becomes Stop only when the kit says it is recording', async () => {
    const kit = new FakeKit()
    let release!: () => void
    const real = kit.recordStart.bind(kit)
    kit.recordStart = () => new Promise<void>((ok, bad) => { release = () => real().then(ok, bad) })
    await onKitScreen(kit)
    fireEvent.click(screen.getByRole('button', { name: 'Record' }))
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull()
    await act(async () => { release() })
    expect(await screen.findByRole('button', { name: 'Stop' })).toBeInTheDocument()
  })

  it('shows the timer as mm:ss with the size, and warns from 4:30', async () => {
    const kit = await onKitScreen()
    fireEvent.click(screen.getByRole('button', { name: 'Record' }))
    await screen.findByRole('button', { name: 'Stop' })
    act(() => kit.advance(42))
    expect(screen.getByText('00:42')).toBeInTheDocument()
    expect(screen.getByText('756 MB')).toBeInTheDocument()
    expect(screen.queryByText('Stops at 5:00')).toBeNull()
    act(() => kit.advance(228))
    expect(screen.getByText('04:30')).toBeInTheDocument()
    expect(screen.getByText('Stops at 5:00')).toBeInTheDocument()
  })

  it('a refused record shows the kit\'s reason', async () => {
    const kit = await onKitScreen()
    kit.recordStart = async () => { throw new KitError('not enough space on the kit: delete some recordings first') }
    fireEvent.click(screen.getByRole('button', { name: 'Record' }))
    expect(await screen.findByText('not enough space on the kit: delete some recordings first')).toBeInTheDocument()
  })

  it('losing the link shows the banner and disables the buttons; reconnecting mid-recording brings Stop back', async () => {
    const kit = await onKitScreen()
    fireEvent.click(screen.getByRole('button', { name: 'Record' }))
    await screen.findByRole('button', { name: 'Stop' })
    act(() => kit.dropLink())
    expect(screen.getByText('Reconnecting. The kit keeps recording.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Stop' })).toBeDisabled()
    await act(async () => { kit.advance(20); kit.restoreLink() })
    expect(screen.queryByText('Reconnecting. The kit keeps recording.')).toBeNull()
    expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled()
    expect(screen.getByText('00:20')).toBeInTheDocument()
  })

  it('shows the kit\'s error when the camera is unavailable, and a waiting note while it starts', async () => {
    const kit = await onKitScreen()
    act(() => kit.setCamera(false))
    expect(screen.getByText('Starting the camera…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Record' })).toBeDisabled()
    act(() => kit.setCamera(false, 'camera not found (is the USB cable seated?)'))
    expect(screen.getByText('camera not found (is the USB cable seated?)')).toBeInTheDocument()
  })

  it('lists recordings after a stop and deletes only after confirmation', async () => {
    const kit = await onKitScreen()
    fireEvent.click(screen.getByRole('button', { name: 'Record' }))
    await screen.findByRole('button', { name: 'Stop' })
    act(() => kit.advance(65))
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    expect(await screen.findByText('1 min 5 s')).toBeInTheDocument()
    expect(screen.getByText(/On kit/)).toBeInTheDocument()
    const del = vi.spyOn(kit, 'deleteRecording')
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    fireEvent.click(screen.getByRole('button', { name: /^Delete/ }))
    expect(confirm).toHaveBeenCalledWith('Delete this recording from the kit?')
    expect(del).not.toHaveBeenCalled()
    confirm.mockReturnValue(true)
    fireEvent.click(screen.getByRole('button', { name: /^Delete/ }))
    await waitFor(() => expect(screen.queryByText('1 min 5 s')).toBeNull())
    confirm.mockRestore()
  })

  it('preview explains itself when the kit has no address, and loads the stream when it has', async () => {
    const kit = await onKitScreen()
    expect(screen.getByText('Preview needs the kit on the same Wi-Fi as this phone')).toBeInTheDocument()
    act(() => kit.setIp('172.20.10.3'))
    expect(screen.getByAltText('Live view from the kit')).toHaveAttribute('src', expect.stringContaining('http://172.20.10.3:8770/preview.mjpg'))
    expect(screen.getByAltText('Live view from the kit')).toHaveClass('flipped')       // the kit's camera sits upside down
  })
})
