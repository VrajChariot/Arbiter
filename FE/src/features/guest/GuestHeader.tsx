import { useMutation, useQueryClient } from '@tanstack/react-query'
import { NavLink, useNavigate } from 'react-router'
import { guestLogoutMutation } from '@/client/@tanstack/react-query.gen'
import { Logo } from '@/components/logo'
import { Button } from '@/components/ui/button'
import { isTabTokenOwner, setTabToken } from '@/lib/api'
import { cn } from '@/lib/utils'
import { t, type Lang } from '@/lib/i18n'

const navLink = ({ isActive }: { isActive: boolean }) =>
  cn(
    't-sans-14 rounded-md px-3 py-1.5 text-foreground/70 outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring',
    isActive && 'bg-muted text-foreground',
  )

export function GuestHeader({ lang }: { lang: Lang }) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const logout = useMutation({
    ...guestLogoutMutation(),
    // Success or failure, the guest leaves: drop every cached guest answer first.
    onSettled: () => {
      setTabToken('guest', null)
      queryClient.clear()
      navigate('/guest/login', { replace: true })
    },
  })

  const signOut = () => {
    if (!isTabTokenOwner('guest')) {
      setTabToken('guest', null)
      queryClient.clear()
      navigate('/guest/login', { replace: true })
      return
    }
    logout.mutate({})
  }

  return (
    <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3 sm:px-6">
      <div className="flex min-w-0 items-center gap-2">
        <Logo className="w-10" />
        <nav aria-label={t(lang, 'guestportal.nav.label')} className="flex items-center gap-1">
          <NavLink to="/guest" end className={navLink}>
            {t(lang, 'guestportal.nav.stay')}
          </NavLink>
          <NavLink to="/guest/support" className={navLink}>
            {t(lang, 'guestportal.nav.support')}
          </NavLink>
        </nav>
      </div>
      <Button variant="secondary" disabled={logout.isPending} onClick={signOut}>
        {t(lang, 'guestportal.nav.signOut')}
      </Button>
    </header>
  )
}
