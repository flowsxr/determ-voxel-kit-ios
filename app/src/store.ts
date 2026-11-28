// Which kit this phone used last. A convenience only: the app works without it.
export interface SavedKit { id: string; name: string }
const KEY = 'determ.kit'

export function loadKit(): SavedKit | null {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? 'null')
    return v && typeof v.id === 'string' && typeof v.name === 'string' ? v : null
  } catch { return null }
}
export function saveKit(k: SavedKit) { try { localStorage.setItem(KEY, JSON.stringify(k)) } catch { /* private mode */ } }
export function clearKit() { try { localStorage.removeItem(KEY) } catch { /* private mode */ } }
