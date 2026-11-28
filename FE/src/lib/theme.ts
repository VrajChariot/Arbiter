import { useCallback, useState } from 'react'

const KEY = 'arbiter-theme'

function apply(dark: boolean) {
  document.documentElement.classList.toggle('dark', dark)
}

export function initTheme() {
  apply(localStorage.getItem(KEY) === 'dark')
}

export function useTheme() {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains('dark'))
  const toggle = useCallback(() => {
    const next = !document.documentElement.classList.contains('dark')
    apply(next)
    localStorage.setItem(KEY, next ? 'dark' : 'light')
    setDark(next)
  }, [])
  return { dark, toggle }
}
