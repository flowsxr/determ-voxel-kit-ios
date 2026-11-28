import { describe, expect, it } from 'vitest'
import { pictureSide } from './MeshView'

describe('pictureSide', () => {
  it('keeps a small picture as it is', () => expect(pictureSide(2048, 16384)).toBe(2048))
  it('holds a large picture to what a phone can spare', () => expect(pictureSide(8192, 16384)).toBe(4096))
  it('never exceeds what the device can draw', () => expect(pictureSide(8192, 2048)).toBe(2048))
})
