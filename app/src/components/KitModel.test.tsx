import { act, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { FakeKit } from '../kit/FakeKit'
import { KitModel } from './KitModel'
import { Tilt } from './Tilt'

describe('KitModel', () => {
  it('draws on a canvas described as a picture of the kit', () => {
    render(<KitModel />)
    expect(screen.getByLabelText('The Determ kit').tagName).toBe('CANVAS')
  })

  it('shows nothing where 3D drawing is unavailable', () => {
    render(<KitModel />)                                   // the test browser has no WebGL
    expect(screen.getByLabelText('The Determ kit')).toHaveAttribute('hidden')
  })
})

describe('Tilt', () => {
  it('shows the kit model beside the level reading', () => {
    render(<Tilt kit={new FakeKit()} />)
    expect(screen.getByLabelText('The Determ kit')).toBeInTheDocument()
  })
})

describe('Tilt reading', () => {
  const lying = (up: [number, number, number]) => {        // an orientation whose "up", in the sensor's axes, is `up`
    const [x, y, z] = up, w = 1 + z, n = Math.hypot(w, y, x)
    return [w / n, y / n, -x / n, 0] as [number, number, number, number]
  }
  const show = (up: [number, number, number]) => {
    const kit = new FakeKit()
    render(<Tilt kit={kit} />)
    act(() => kit.emitMotion(lying(up)))
  }

  it('shows the model alone, with no words over the picture, and still names the tilt for screen readers', () => {
    show([-Math.sin(Math.PI / 9), 0, Math.cos(Math.PI / 9)])
    const tilt = screen.getByRole('group', { name: 'Tilt 20 degrees' })
    expect(tilt.textContent).toBe('')
  })
})
