import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Navigate, useNavigate, useSearchParams } from 'react-router'
import { loginMutation, loginVerifyMutation, meQueryKey } from '@/client/@tanstack/react-query.gen'
import { Logo } from '@/components/logo'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { ApiError, errorMessage, isUnauthorized } from '@/lib/api'
import { t } from '@/lib/i18n'
import { roleHome, safeNext } from './roles'
import { useMe } from './useMe'

// Demo shortcuts fill the email only. Passwords are never in the repo or the UI.
const DEMO_ACCOUNTS = [
  { label: 'Aylin, specialist', email: 'aylin.demir@arbio.example' },
  { label: 'Lena, specialist', email: 'lena.hartmann@arbio.example' },
  { label: 'Marek, specialist', email: 'marek.nowak@arbio.example' },
  { label: 'Tomás, specialist', email: 'tomas.ribeiro@arbio.example' },
  { label: 'Priya, manager', email: 'priya.menon@arbio.example' },
]

export function LoginPage() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { data: me, error: meError } = useMe()
  const emailRef = useRef<HTMLInputElement>(null)
  const codeRef = useRef<HTMLInputElement>(null)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [challengeId, setChallengeId] = useState<string | null>(null)
  const [code, setCode] = useState('')
  const [error, setError] = useState<string | null>(null)

  useEffect(() => emailRef.current?.focus(), [])
  useEffect(() => {
    if (challengeId) codeRef.current?.focus()
  }, [challengeId])

  const finish = () => {
    navigate(safeNext(params.get('next')) ?? roleHome(), { replace: true })
  }

  const login = useMutation({
    ...loginMutation(),
    onSuccess: (result) => {
      if (result.status === 'second_factor_required' && result.challenge_id) {
        setChallengeId(result.challenge_id)
        setCode('')
        return
      }
      if (result.me) {
        queryClient.setQueryData(meQueryKey(), result.me)
        finish()
      }
    },
    onError: (e) => {
      // On the login form a 401 means wrong credentials, and the server's text says so.
      setError(e instanceof ApiError && e.status === 401 ? e.message : errorMessage(e, t('en', 'error.generic')))
      emailRef.current?.focus()
    },
  })

  const verify = useMutation({
    ...loginVerifyMutation(),
    onSuccess: (result) => {
      if (result.me) {
        queryClient.setQueryData(meQueryKey(), result.me)
        finish()
      }
    },
    onError: (e) => {
      // Wrong, expired, or spent codes all read the same, on purpose.
      setError(e instanceof ApiError && e.status === 401 ? e.message : errorMessage(e, t('en', 'error.generic')))
      setCode('')
      codeRef.current?.focus()
    },
  })

  // A 401 means the cached `me` is stale (session expired): do not bounce back into a page that sends us here.
  const signedIn = me && !isUnauthorized(meError)
  if (signedIn && !login.isPending && !verify.isPending) return <Navigate to={safeNext(params.get('next')) ?? roleHome()} replace />

  const submit = (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    login.mutate({ body: { email, password } })
  }

  const submitCode = (e: FormEvent) => {
    e.preventDefault()
    if (!challengeId) return
    setError(null)
    verify.mutate({ body: { challenge_id: challengeId, code } })
  }

  const backToPassword = () => {
    setChallengeId(null)
    setCode('')
    setError(null)
    setPassword('')
    emailRef.current?.focus()
  }

  if (challengeId) {
    return (
      <main className="flex min-h-dvh items-center justify-center p-6">
        <Card className="w-full max-w-100">
          <Logo className="mb-6 w-15" />
          <h1 className="t-display-24">{t('en', 'login.codeTitle')}</h1>
          <p className="t-sans-14 mt-2 text-foreground/70">{t('en', 'login.codeHint')}</p>
          <form onSubmit={submitCode} className="mt-6 flex flex-col gap-4" noValidate>
            <div>
              <Label htmlFor="code">{t('en', 'login.codeLabel')}</Label>
              <Input
                id="code"
                ref={codeRef}
                autoComplete="one-time-code"
                inputMode="numeric"
                maxLength={6}
                value={code}
                onChange={(e) => setCode(e.target.value.replace(/\s/g, ''))}
                aria-invalid={error ? true : undefined}
                required
              />
            </div>
            {error && (
              <p role="alert" className="t-sans-14 text-destructive">
                {error}
              </p>
            )}
            <Button type="submit" variant="primary" loading={verify.isPending} className="w-full">
              {t('en', 'login.codeSubmit')}
            </Button>
            <Button type="button" variant="secondary" className="w-full" onClick={backToPassword}>
              {t('en', 'login.codeBack')}
            </Button>
          </form>
        </Card>
      </main>
    )
  }

  return (
    <main className="flex min-h-dvh items-center justify-center p-6">
      <Card className="w-full max-w-100">
        <Logo className="mb-6 w-15" />
        <h1 className="t-display-24">{t('en', 'login.title')}</h1>
        <form onSubmit={submit} className="mt-6 flex flex-col gap-4" noValidate>
          <div>
            <Label htmlFor="email">{t('en', 'login.email')}</Label>
            <Input
              id="email"
              ref={emailRef}
              type="email"
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              aria-invalid={error ? true : undefined}
              required
            />
          </div>
          <div>
            <Label htmlFor="password">{t('en', 'login.password')}</Label>
            <Input
              id="password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              aria-invalid={error ? true : undefined}
              required
            />
          </div>
          {error && (
            <p role="alert" className="t-sans-14 text-destructive">
              {error}
            </p>
          )}
          <Button type="submit" variant="primary" loading={login.isPending} className="w-full">
            {t('en', 'login.submit')}
          </Button>
        </form>
        <div className="mt-6">
          <p className="t-sans-12uc text-foreground/70">{t('en', 'login.demo')}</p>
          <div className="mt-2 flex flex-wrap gap-2">
            {DEMO_ACCOUNTS.map((a) => (
              <Button
                key={a.email}
                type="button"
                variant="secondary"
                onClick={() => {
                  setEmail(a.email)
                  document.getElementById('password')?.focus()
                }}
              >
                {a.label}
              </Button>
            ))}
          </div>
        </div>
      </Card>
    </main>
  )
}
