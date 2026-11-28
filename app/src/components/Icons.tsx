/** Small stroke icons. Decorative: always paired with visible text or an aria-label on the button. */
type P = { size?: number; className?: string }
const base = (size = 20, className = 'ico') => ({
  width: size, height: size, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.8,
  strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const, 'aria-hidden': true, className,
})

export const Spinner = ({ size = 18, className = 'ico spin' }: P) => (
  <svg {...base(size, className)}><path d="M12 3a9 9 0 1 0 9 9" /></svg>
)
export const Alert = ({ size, className }: P) => (
  <svg {...base(size, className)}><circle cx="12" cy="12" r="9" /><path d="M12 7.5v5.5M12 16.5v.01" /></svg>
)
export const Bluetooth = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="m7 7 10 10-5 4V3l5 4L7 17" /></svg>
)
export const Wifi = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M2.5 9a14 14 0 0 1 19 0M5.5 12.5a9.5 9.5 0 0 1 13 0M8.6 16a5 5 0 0 1 6.8 0M12 19.5v.01" /></svg>
)
export const WifiOff = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M3 3l18 18M8.6 16a5 5 0 0 1 6.8 0M12 19.5v.01M5.5 12.5a9.5 9.5 0 0 1 4-2.3M14.8 10.4a9.5 9.5 0 0 1 3.7 2.1M2.5 9a14 14 0 0 1 4.3-2.8M11 5.04A14 14 0 0 1 21.5 9" /></svg>
)
export const Play = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M8 5.5v13l10.5-6.5z" fill="currentColor" stroke="none" /></svg>
)
export const Replay = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M4 12a8 8 0 1 0 2.4-5.7M4 4v4.5h4.5" /></svg>
)
export const Close = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M6 6l12 12M18 6 6 18" /></svg>
)
export const Trash = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12.5a1.5 1.5 0 0 0 1.5 1.5h7a1.5 1.5 0 0 0 1.5-1.5L18 7M9 7V4.5h6V7" /></svg>
)
export const Sliders = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M4 7h10M18 7h2M4 17h2M10 17h10" /><circle cx="16" cy="7" r="2" /><circle cx="8" cy="17" r="2" /></svg>
)
export const Cube = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M12 3 20 7.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9" /></svg>
)
export const Upload = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M12 16V4M7 9l5-5 5 5M5 20h14" /></svg>
)
export const Share = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M12 15V3M7.5 7.5 12 3l4.5 4.5M7 11H5.5A1.5 1.5 0 0 0 4 12.5v7A1.5 1.5 0 0 0 5.5 21h13a1.5 1.5 0 0 0 1.5-1.5v-7a1.5 1.5 0 0 0-1.5-1.5H17" /></svg>
)
export const Check = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="m5 12.5 4.5 4.5L19 7.5" /></svg>
)
export const Reset = ({ size, className }: P) => (
  <svg {...base(size, className)}><path d="M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5" /><circle cx="12" cy="12" r="2" /></svg>
)

/** Four bars from the received signal strength. -55 dBm or better is full. */
export function Signal({ rssi }: { rssi: number }) {
  const bars = rssi >= -55 ? 4 : rssi >= -67 ? 3 : rssi >= -78 ? 2 : 1
  return (
    <svg width="18" height="14" viewBox="0 0 18 14" aria-hidden="true">
      {[0, 1, 2, 3].map((i) => (
        <rect key={i} x={i * 5} y={10 - i * 3.3} width="3" height={4 + i * 3.3} rx="1"
          fill="currentColor" opacity={i < bars ? 1 : 0.25} />
      ))}
    </svg>
  )
}
