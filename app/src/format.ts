export const clock = (seconds: number) =>
  `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`

export const duration = (seconds: number) =>
  seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`

export const size = (mb: number) => (mb >= 1000 ? `${(mb / 1000).toFixed(1)} GB` : `${mb} MB`)

export const message = (e: unknown) => (e instanceof Error ? e.message : String(e))

/** "rec_20261128_141503" → "28 Nov, 14:15". Falls back to the raw name if it does not parse. */
export function when(name: string) {
  const m = /^rec_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})/.exec(name)
  if (!m) return name.slice(4)
  const d = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5])
  return `${d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })}, ${m[4]}:${m[5]}`
}
