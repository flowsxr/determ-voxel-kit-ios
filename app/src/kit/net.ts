// Getting data (not pictures) from the kit's little web server over Wi-Fi.
//
// Pictures load in an <img> anywhere. Data needs fetch(), and an iPhone app's web view may refuse to fetch from a
// plain-http address. So: try fetch, and if it fails inside the app, ask through the phone's own networking instead,
// which has no such rule. Whichever worked is used from then on.

export type Get = (url: string) => Promise<ArrayBuffer>

export function makeGetter(web: Get, findNative: () => Promise<Get | null>): Get {
  let preferNative = false
  let native: Get | null | undefined
  return async (url) => {
    if (!preferNative) {
      try { return await web(url) } catch (e) {
        if (native === undefined) native = await findNative().catch(() => null)
        if (!native) throw e
      }
    }
    try {
      const out = await native!(url)
      preferNative = true
      return out
    } catch (e) {
      preferNative = false                 // perhaps the kit was just away: start from the top next time
      throw e
    }
  }
}

async function webGet(url: string): Promise<ArrayBuffer> {
  const r = await fetch(url)
  if (!r.ok) throw new Error(`The kit answered ${r.status}`)
  return r.arrayBuffer()
}

async function nativeGetter(): Promise<Get | null> {
  const { Capacitor, CapacitorHttp } = await import('@capacitor/core')
  if (!Capacitor.isNativePlatform()) return null
  return async (url) => {
    const r = await CapacitorHttp.get({ url, responseType: 'arraybuffer' })
    if (r.status >= 400) throw new Error(`The kit answered ${r.status}`)
    const text = atob(String(r.data))                    // binary comes across the bridge as base64
    const out = new Uint8Array(text.length)
    for (let i = 0; i < text.length; i++) out[i] = text.charCodeAt(i)
    return out.buffer
  }
}

/** Bytes from the kit. */
export const getBytes: Get = makeGetter(webGet, nativeGetter)

/** JSON from the kit. */
export async function getJson<T = unknown>(url: string): Promise<T> {
  return JSON.parse(new TextDecoder().decode(await getBytes(url))) as T
}
