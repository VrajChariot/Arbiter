import type { InputHTMLAttributes, Ref } from 'react'
import { cn } from '@/lib/utils'

export function Input({
  className,
  ref,
  ...rest
}: InputHTMLAttributes<HTMLInputElement> & { ref?: Ref<HTMLInputElement> }) {
  return (
    <input
      ref={ref}
      className={cn(
        't-sans-14 h-10 w-full rounded-md bg-input px-3 text-foreground placeholder:text-muted-foreground',
        'aria-[invalid=true]:outline-2 aria-[invalid=true]:outline-destructive',
        className,
      )}
      {...rest}
    />
  )
}
