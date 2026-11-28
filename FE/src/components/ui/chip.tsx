import type { HTMLAttributes } from 'react'
import { cn } from '@/lib/utils'

/** Status families from design-system/foundations.md. Label text carries the meaning; the dot is decoration. */
export type ChipTone = 'neutral' | 'info' | 'warn' | 'ok' | 'danger'

const tones: Record<ChipTone, string> = {
  neutral: 'bg-background text-text-default ring-1 ring-inset ring-border',
  info: 'bg-info text-info-foreground',
  warn: 'bg-warning text-warning-foreground',
  ok: 'bg-success text-success-foreground',
  danger: 'bg-danger text-danger-foreground',
}

export function Chip({ tone = 'neutral', className, children, ...rest }: HTMLAttributes<HTMLSpanElement> & { tone?: ChipTone }) {
  return (
    <span
      className={cn(
        't-mono-12uc inline-flex h-6 shrink-0 items-center gap-1.5 rounded-md px-2.5 whitespace-nowrap',
        tones[tone],
        className,
      )}
      {...rest}
    >
      <span aria-hidden className="size-1.5 rounded-full bg-current" />
      {children}
    </span>
  )
}
