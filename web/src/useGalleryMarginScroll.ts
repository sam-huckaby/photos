import { useEffect, type RefObject } from 'react'

/** Forward wheel input over the gallery's surrounding margins, not the rest of the app. */
export function useGalleryMarginScroll(ref: RefObject<HTMLDivElement | null>) {
  useEffect(() => {
    const gallery = ref.current
    const workspace = gallery?.closest<HTMLElement>('.workspace')
    if (!gallery || !workspace) return
    const wheel = (event: WheelEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.shiftKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY)) return
      const target = event.target
      if (!(target instanceof Element) || gallery.contains(target)) return // Native scrolling, once only.
      if (document.querySelector('dialog[open], .viewer') || target.closest('button, input, select, textarea, a, [contenteditable="true"]')) return
      const bounds = gallery.getBoundingClientRect()
      if (event.clientY < bounds.top || event.clientY >= bounds.bottom) return
      // Do not steal wheel input from independent scrollable panels.
      for (let node: Element | null = target; node && node !== workspace; node = node.parentElement) {
        if (node.scrollHeight > node.clientHeight && /^(auto|scroll|overlay)$/.test(getComputedStyle(node).overflowY)) return
      }
      const unit = event.deltaMode === WheelEvent.DOM_DELTA_PAGE ? gallery.clientHeight
        : event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16 : 1
      const next = Math.max(0, Math.min(gallery.scrollHeight - gallery.clientHeight, gallery.scrollTop + event.deltaY * unit))
      if (next === gallery.scrollTop) return // Preserve normal scroll chaining at the ends.
      event.preventDefault()
      gallery.scrollTop = next
    }
    workspace.addEventListener('wheel', wheel, { passive: false })
    return () => workspace.removeEventListener('wheel', wheel)
  }, [ref])
}
