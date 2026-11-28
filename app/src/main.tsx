import React from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { FakeKit } from './kit/FakeKit'
import type { KitLink } from './kit/KitLink'
import { clearKit, loadKit } from './store'
import './styles.css'

/** On a phone the pretend kit is a demo the person asks for ("Try without a kit"); the address remembers the choice. */
async function makeKit(): Promise<{ kit: KitLink; demo?: 'offer' | 'on' }> {
  const { Capacitor } = await import('@capacitor/core')
  if (!Capacitor.isNativePlatform()) return { kit: new FakeKit(true) }   // in a desktop browser there is no kit: show the screens with a pretend one
  if (new URLSearchParams(location.search).has('fake')) return { kit: new FakeKit(true), demo: 'on' }
  if (loadKit()?.id === FakeKit.ID) clearKit()                           // the app was closed during a demo: do not look for the pretend kit
  const { BleKit } = await import('./kit/BleKit')
  return { kit: new BleKit(), demo: 'offer' }
}

const setDemo = (on: boolean) => { clearKit(); location.search = on ? '?fake' : '' }

makeKit().then(({ kit, demo }) => createRoot(document.getElementById('root')!).render(
  <React.StrictMode><App kit={kit} demo={demo} onDemo={setDemo} /></React.StrictMode>))
