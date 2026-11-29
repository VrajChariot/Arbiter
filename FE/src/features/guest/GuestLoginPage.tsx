import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router'
import {
  guestDemoAccountsOptions,
  guestDemoLoginMutation,
  guestMeQueryKey,
} from '@/client/@tanstack/react-query.gen'
import type { GuestDemoAccount } from '@/client/types.gen'
import { Logo } from '@/components/logo'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { releaseSharedTabToken } from '@/lib/api'
import { browserLang, formatDate, t, type Lang, type StringKey } from '@/lib/i18n'

const GROUPS = ['in_house', 'upcoming', 'past'] as const
const GROUP_KEY: Record<GuestDemoAccount['stay'], StringKey> = {
  in_house: 'guestportal.login.group.inHouse',
  upcoming: 'guestportal.login.group.upcoming',
  past: 'guestportal.login.group.past',
}

const STAY_KEY: Record<GuestDemoAccount['stay'], StringKey> = {
  in_house: 'guestportal.login.inHouse',
  upcoming: 'guestportal.login.upcoming',
  past: 'guestportal.login.past',
}

function languageName(code: string, lang: Lang): string {
  return new Intl.DisplayNames([lang], { type: 'language' }).of(code) ?? code
}

function stayLabel(account: GuestDemoAccount, lang: Lang): string {
  if (account.stay === 'upcoming') {
    return t(lang, STAY_KEY.upcoming, { date: formatDate(account.check_in, lang) })
  }
  if (account.stay === 'past') {
    return t(lang, STAY_KEY.past, { date: formatDate(account.check_out, lang) })
  }
  return t(lang, STAY_KEY.in_house)
}

export function GuestLoginPage() {
  const lang = browserLang()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const accounts = useQuery({ ...guestDemoAccountsOptions(), retry: false })
  const login = useMutation({
    ...guestDemoLoginMutation(),
    onSuccess: (me) => {
      // Drop anything cached for a previous guest, then seed the signed-in one.
      queryClient.clear()
      queryClient.setQueryData(guestMeQueryKey(), me)
      navigate('/guest', { replace: true })
    },
  })

  return (
    <main className="mx-auto flex min-h-dvh max-w-160 flex-col gap-6 p-4 sm:p-6">
      <Logo className="w-10" />
      <header className="flex flex-col gap-2">
        <h1 className="t-display-24 text-balance">{t(lang, 'guestportal.login.title')}</h1>
        <p className="t-sans-14 text-foreground/70">{t(lang, 'guestportal.login.hint')}</p>
      </header>

      {accounts.isPending && (
        <div className="flex flex-col gap-3" aria-busy="true">
          <Skeleton className="h-18 w-full rounded-card" />
          <Skeleton className="h-18 w-full rounded-card" />
          <Skeleton className="h-18 w-full rounded-card" />
        </div>
      )}

      {accounts.isError && (
        <div className="flex flex-col items-start gap-3">
          <p role="alert" className="t-sans-14">
            {t(lang, 'guestportal.login.error')}
          </p>
          <Button variant="secondary" onClick={() => void accounts.refetch()}>
            {t(lang, 'tryAgain')}
          </Button>
        </div>
      )}

      {accounts.isSuccess && accounts.data.length === 0 && (
        <p className="t-sans-14 text-foreground/70">{t(lang, 'guestportal.login.empty')}</p>
      )}

      {accounts.isSuccess &&
        GROUPS.map((stay) => {
          const group = accounts.data.filter((account) => account.stay === stay)
          if (group.length === 0) return null
          return (
            <section key={stay} aria-labelledby={`stay-${stay}`} className="flex flex-col gap-3">
              <h2 id={`stay-${stay}`} className="t-display-16">
                {t(lang, GROUP_KEY[stay])} <span className="t-mono-12 text-foreground/70">{group.length}</span>
              </h2>
              <ul className="flex flex-col gap-3">
                {group.map((account) => (
                  <li key={account.reservation_id}>
                    <button
                      type="button"
                      disabled={login.isPending}
                      onClick={() => {
                        releaseSharedTabToken('guest')
                        login.mutate({ body: { reservation_id: account.reservation_id } })
                      }}
                      className="flex w-full min-w-0 flex-col gap-1 rounded-card border border-border bg-card p-4 text-left outline-none transition-colors hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"
                    >
                      <span className="t-display-16">{account.guest_name}</span>
                      <span className="t-sans-14 text-foreground/70">
                        {account.unit_name}
                        {stay !== 'in_house' && ` · ${stayLabel(account, lang)}`} ·{' '}
                        {languageName(account.language, lang)}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          )
        })}

      {login.isError && (
        <p role="alert" className="t-sans-14">
          {t(lang, 'guestportal.login.error')}
        </p>
      )}
    </main>
  )
}
