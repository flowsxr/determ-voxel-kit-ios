import { describe, expect, it, vi } from 'vitest'
import { FakeKit } from './FakeKit'
import { KitError, type KitStatus } from './KitLink'

async function connected() {
  const kit = new FakeKit()
  const seen: KitStatus[] = []
  kit.onStatus((s) => seen.push(s))
  await kit.connect('fake-1')
  return { kit, seen, last: () => seen[seen.length - 1] }
}

describe('FakeKit behaves like the kit', () => {
  it('scan reports a kit and can be stopped', async () => {
    const kit = new FakeKit()
    const found = vi.fn()
    const stop = await kit.scan(found)
    expect(found).toHaveBeenCalledWith(expect.objectContaining({ name: 'Determ-5992e0' }))
    stop()
  })
  it('connect delivers a status at once', async () => {
    const { last } = await connected()
    expect(last()).toMatchObject({ state: 'idle', camera: true, rec: null, preview_port: 8770 })
  })
  it('recordStart flips status to recording and notifies', async () => {
    const { kit, last } = await connected()
    await kit.recordStart()
    expect(last().state).toBe('recording')
    expect(last().rec?.name).toMatch(/^rec_\d{8}_\d{6}$/)
    await expect(kit.recordStart()).rejects.toThrow('already recording')
  })
  it('recordings() grows after stop', async () => {
    const { kit, last } = await connected()
    expect(await kit.recordings()).toHaveLength(0)
    await kit.recordStart()
    const name = last().rec!.name
    await kit.recordStop()
    expect(last().state).toBe('idle')
    expect((await kit.recordings()).map((r) => r.name)).toEqual([name])
    await kit.deleteRecording(name)
    expect(await kit.recordings()).toHaveLength(0)
  })
  it('wifiJoin with the wrong password rejects with the kit\'s words', async () => {
    const { kit, last } = await connected()
    kit.setOnline(false)
    await expect(kit.wifiJoin('x', 'wrong')).rejects.toThrow(new KitError('wrong password'))
    expect(last().online).toBe(false)
    await kit.wifiJoin('Studio', 'right-password')
    expect(last()).toMatchObject({ online: true, wifi_ssid: 'Studio' })
  })
  it('a dropped link notifies, the kit keeps recording, and reconnecting shows the truth', async () => {
    const { kit, last } = await connected()
    const link = vi.fn()
    kit.onLinkChange(link)
    await kit.recordStart()
    kit.dropLink()
    expect(link).toHaveBeenLastCalledWith(false)
    await expect(kit.recordStop()).rejects.toThrow(KitError)
    kit.restoreLink()
    expect(link).toHaveBeenLastCalledWith(true)
    expect(last().state).toBe('recording')
  })
  it('unsubscribing stops deliveries', async () => {
    const kit = new FakeKit()
    const cb = vi.fn()
    const off = kit.onStatus(cb)
    off()
    await kit.connect('fake-1')
    expect(cb).not.toHaveBeenCalled()
  })
})
