import { useEffect, type ReactNode } from 'react'
import { Close } from './Icons'

/** A bottom sheet over the current screen. Closes on the scrim, the Done button or Escape. */
export function Sheet({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="sheet-scrim" onClick={(e) => { if (e.target === e.currentTarget) onClose() }}>
      <div className="sheet" role="dialog" aria-modal="true" aria-label={title}>
        <span className="grabber" aria-hidden="true" />
        <header className="topbar">
          <h1>{title}</h1>
          <button className="icon-btn" aria-label="Done" onClick={onClose}><Close size={18} /></button>
        </header>
        {children}
      </div>
    </div>
  )
}
