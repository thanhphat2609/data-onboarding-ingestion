import { useEffect, useRef } from 'react'
import { useBlocker } from 'react-router'

/**
 * Asks before a form with unsaved changes is left, by a link, the back button or closing the tab.
 * Returns a function to call after a save, right before navigating away.
 */
export function useUnsavedChanges(dirty: boolean) {
  const saved = useRef(false)

  useBlocker(
    ({ currentLocation, nextLocation }) =>
      dirty &&
      !saved.current &&
      currentLocation.pathname !== nextLocation.pathname &&
      !window.confirm('Leave without saving? Your changes will be lost.'),
  )

  useEffect(() => {
    if (!dirty) return
    const ask = (event: BeforeUnloadEvent) => {
      if (!saved.current) event.preventDefault()
    }
    window.addEventListener('beforeunload', ask)
    return () => window.removeEventListener('beforeunload', ask)
  }, [dirty])

  return () => {
    saved.current = true
  }
}
