import type { ReactNode } from 'react'
import { Card } from '@/components/ui/card'
import { Logo } from '@/components/logo'

/** Centered card for 401 / 403 / not-found / invalid-link states. Plain sentence, one action. */
export function StatusCard({
  title,
  children,
  role,
  embedded = false,
}: {
  title: string
  children?: ReactNode
  role?: 'alert' | 'status'
  /** Inside the staff shell: no full-height centering. */
  embedded?: boolean
}) {
  return (
    <main className={`flex items-center justify-center p-6 ${embedded ? 'min-h-[50dvh]' : 'min-h-dvh'}`}>
      <Card className="w-full max-w-md" role={role}>
        <Logo className="mb-6 w-15" />
        <h1 className="t-display-20 text-balance">{title}</h1>
        {children && <div className="mt-6">{children}</div>}
      </Card>
    </main>
  )
}
