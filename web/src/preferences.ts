import { useSyncExternalStore } from 'react'

const mapTilesKey = 'photos-map-tiles'
const changeEvent = 'photos-preferences-change'
function readMapTiles() {
  try { return localStorage.getItem(mapTilesKey) !== 'false' }
  catch { return true }
}
function subscribe(listener: () => void) {
  window.addEventListener('storage', listener)
  window.addEventListener(changeEvent, listener)
  return () => {
    window.removeEventListener('storage', listener)
    window.removeEventListener(changeEvent, listener)
  }
}
export function useMapTilesEnabled() {
  return useSyncExternalStore(subscribe, readMapTiles, () => true)
}
export function setMapTilesEnabled(enabled: boolean) {
  localStorage.setItem(mapTilesKey, String(enabled))
  window.dispatchEvent(new Event(changeEvent))
}
