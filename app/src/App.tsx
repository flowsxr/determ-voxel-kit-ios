import { useCallback, useEffect, useState } from 'react'
import type { FoundKit, KitLink, KitStatus } from './kit/KitLink'
import { FindKit } from './screens/FindKit'
import { Kit } from './screens/Kit'
import { clearKit, loadKit, saveKit, type SavedKit } from './store'

/** demo: 'offer' shows "Try without a kit" on the first screen, 'on' means the kit is a pretend one. */
export default function App({ kit, demo, onDemo }: { kit: KitLink; demo?: 'offer' | 'on'; onDemo?: (on: boolean) => void }) {
  const [current, setCurrent] = useState<SavedKit | null>(() => loadKit())
  const [status, setStatus] = useState<KitStatus | null>(null)
  const [linked, setLinked] = useState(false)
  const [trouble, setTrouble] = useState<string | null>(null)

  useEffect(() => {
    const offStatus = kit.onStatus(setStatus)
    const offLink = kit.onLinkChange((up) => { setLinked(up); if (up) setTrouble(null) })
    return () => { offStatus(); offLink() }
  }, [kit])

  // On launch, go straight back to the kit this phone used last. BleKit keeps retrying on its own.
  useEffect(() => {
    const saved = loadKit()
    if (saved) kit.connect(saved.id).catch((e) => setTrouble(e instanceof Error ? e.message : String(e)))   // BleKit keeps trying
  }, [kit])

  const pick = useCallback(async (k: FoundKit) => {
    await kit.connect(k.id)
    saveKit({ id: k.id, name: k.name })
    setCurrent({ id: k.id, name: k.name })
  }, [kit])

  const forget = useCallback(() => {
    clearKit()
    setCurrent(null); setStatus(null); setLinked(false); setTrouble(null)
    void kit.disconnect().catch(() => {})
  }, [kit])

  if (!current) return <FindKit kit={kit} onPicked={pick} demo={demo} onDemo={onDemo} />
  return <Kit kit={kit} name={current.name} status={status} linked={linked} trouble={trouble} onForget={forget} />
}
