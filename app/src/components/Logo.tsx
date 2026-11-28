/** Determ's mark, from determtech.com. It follows the text colour, so it works on dark and light. */
export function Logo({ size = 28 }: { size?: number }) {
  return (
    <svg className="logo" role="img" aria-label="Determ" width={size} height={size} viewBox="0 0 206 206">
      <path opacity=".55" fill="currentColor" d="m114.79 0-6.95 25.95c36.07 10.37 62.45 38.43 72.21 72.18l25.96-6.95C193.83 48.47 160.47 12.95 114.79 0" />
      <path opacity=".8" fill="currentColor" d="M105.95 25.42c-2.7-.72-5.4-1.33-8.1-1.84l-6.98 26.06c2.71.43 5.42 1 8.13 1.72 30.98 8.3 52.63 33.99 57.33 63.74l26.08-6.99c-7.2-38.72-35.88-71.83-76.46-82.71Z" />
      <path fill="currentColor" d="M78.64 48.69C35.21 48.69 0 83.9 0 127.34s35.21 78.64 78.64 78.64 78.64-35.21 78.64-78.64-35.21-78.65-78.64-78.65m0 116.91c-21.13 0-38.27-17.13-38.27-38.27S57.5 89.06 78.64 89.06s38.27 17.13 38.27 38.27-17.13 38.27-38.27 38.27" />
    </svg>
  )
}
