import { useEffect, useRef, type ReactNode } from 'react'
import { useEscape, useOutsidePress } from '@/lib/useDismiss'
import { cn } from '@/lib/utils'

type Props = {
  open: boolean
  onClose: () => void
  /** The control the panel hangs off; stays in the flow. */
  anchor: ReactNode
  /** Accessible name of the panel. */
  label: string
  children: ReactNode
  className?: string
}

/** A small floating panel under its anchor. Escape or an outside press closes it; focus goes back to the opener. */
export function Popover({ open, onClose, anchor, label, children, className }: Props) {
  const root = useRef<HTMLDivElement>(null)
  useEscape(open, onClose)
  useOutsidePress(root, open, onClose)

  useEffect(() => {
    if (!open) return
    const opener = document.activeElement as HTMLElement | null
    const node = root.current
    return () => {
      const active = document.activeElement
      if (!active || active === document.body || node?.contains(active)) opener?.focus()
    }
  }, [open])

  return (
    <div ref={root} className="relative">
      {anchor}
      {open && (
        <div
          role="group"
          aria-label={label}
          className={cn(
            'absolute inset-x-0 top-full z-20 mt-2 flex flex-col gap-3 rounded-xl bg-popover p-3 text-popover-foreground shadow-md ring-1 ring-border',
            className,
          )}
        >
          {children}
        </div>
      )}
    </div>
  )
}
