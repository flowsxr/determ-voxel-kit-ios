import { describe, expect, it, vi } from 'vitest'
import { makeGetter } from './net'

const bytes = (...b: number[]) => new Uint8Array(b).buffer

describe('getting data from the kit', () => {
  it('uses the web view when that works', async () => {
    const web = vi.fn(async () => bytes(1, 2)), native = vi.fn(async () => bytes(9))
    const get = makeGetter(web, async () => native)
    expect(new Uint8Array(await get('http://kit/a'))).toEqual(new Uint8Array([1, 2]))
    expect(native).not.toHaveBeenCalled()
  })

  it('falls back to the phone itself when the web view may not ask the kit, and stays there', async () => {
    const web = vi.fn(async () => { throw new TypeError('Load failed') }), native = vi.fn(async () => bytes(7))
    const get = makeGetter(web, async () => native)
    expect(new Uint8Array(await get('http://kit/a'))).toEqual(new Uint8Array([7]))
    await get('http://kit/b')
    expect(web).toHaveBeenCalledTimes(1)                       // not tried again each time
    expect(native).toHaveBeenCalledTimes(2)
  })

  it('in a browser, where there is no other way, the failure stands', async () => {
    const get = makeGetter(async () => { throw new TypeError('Load failed') }, async () => null)
    await expect(get('http://kit/a')).rejects.toThrow('Load failed')
  })

  it('goes back to the web view if the other way fails too (the kit was simply away)', async () => {
    let up = false
    const web = vi.fn(async () => { if (!up) throw new TypeError('Load failed'); return bytes(1) })
    const get = makeGetter(web, async () => async () => { throw new Error('offline') })
    await expect(get('http://kit/a')).rejects.toThrow()
    up = true
    expect(new Uint8Array(await get('http://kit/a'))).toEqual(new Uint8Array([1]))
  })
})
