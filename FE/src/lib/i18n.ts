export type Lang = 'en' | 'de'

const catalog = {
  en: {
    'login.title': 'Log in',
    'login.email': 'Email',
    'login.password': 'Password',
    'login.submit': 'Log in',
    'login.demo': 'Demo accounts',
    'login.sessionExpired': 'Your session expired. Log in again.',
    'forbidden': "You don't have access to this page.",
    'notFound': "This page doesn't exist.",
    'goTo': 'Go to {home}',
    'goHome': 'Go home',
    'error.generic': "That didn't work. Try again.",
    'tryAgain': 'Try again',
    'guest.linkInvalid':
      'This link is invalid or has expired. Please use the latest link from your booking message.',
    'guest.opening': 'Opening your chat…',
    'guest.greeting': 'Hi {name}. Something not right in {unit}? Tell me what\'s happening.',
    'field.title': 'Task',
    'demoBanner': 'Demo data. No real guests are contacted.',
    'nav.console': 'Console',
    'nav.board': 'Board',
    'nav.manager': 'Manager',
    'logout': 'Log out',
    'reconnecting': 'Reconnecting…',
    'backend.up': 'Backend reachable',
    'backend.down': 'Backend not reachable',
    'console.empty': 'Nothing needs you right now.',
    'board.empty': 'No tickets yet. They appear when a guest writes.',
    'manager.empty': 'No units to show yet.',
    'theme.toggle': 'Toggle dark mode',
  },
  de: {
    'login.title': 'Anmelden',
    'login.email': 'E-Mail',
    'login.password': 'Passwort',
    'login.submit': 'Anmelden',
    'login.demo': 'Demo-Konten',
    'login.sessionExpired': 'Deine Sitzung ist abgelaufen. Melde dich erneut an.',
    'forbidden': 'Du hast keinen Zugriff auf diese Seite.',
    'notFound': 'Diese Seite gibt es nicht.',
    'goTo': 'Weiter zu {home}',
    'goHome': 'Zur Startseite',
    'error.generic': 'Das hat nicht geklappt. Versuch es nochmal.',
    'tryAgain': 'Nochmal versuchen',
    'guest.linkInvalid':
      'Dieser Link ist ungültig oder abgelaufen. Bitte nutze den neuesten Link aus deiner Buchungsnachricht.',
    'guest.opening': 'Dein Chat wird geöffnet …',
    'guest.greeting': 'Hallo {name}. Stimmt etwas in {unit} nicht? Schreib mir, was los ist.',
    'field.title': 'Aufgabe',
    'demoBanner': 'Demodaten. Es werden keine echten Gäste kontaktiert.',
    'nav.console': 'Konsole',
    'nav.board': 'Board',
    'nav.manager': 'Manager',
    'logout': 'Abmelden',
    'reconnecting': 'Verbindung wird wiederhergestellt …',
    'backend.up': 'Backend erreichbar',
    'backend.down': 'Backend nicht erreichbar',
    'console.empty': 'Gerade braucht dich nichts.',
    'board.empty': 'Noch keine Tickets. Sie erscheinen, wenn ein Gast schreibt.',
    'manager.empty': 'Noch keine Wohnungen.',
    'theme.toggle': 'Dunkelmodus umschalten',
  },
} as const

export type StringKey = keyof (typeof catalog)['en']

export function t(lang: Lang, key: StringKey, vars?: Record<string, string>): string {
  let s: string = catalog[lang][key]
  for (const [k, v] of Object.entries(vars ?? {})) s = s.replace(`{${k}}`, v)
  return s
}

/** Guest chrome follows the guest's language; before it is known, the browser's. */
export function browserLang(): Lang {
  return navigator.language.toLowerCase().startsWith('de') ? 'de' : 'en'
}

export function guestLang(language: string | undefined): Lang {
  return language === 'de' ? 'de' : language === 'en' ? 'en' : browserLang()
}

export function formatDate(iso: string, lang: Lang): string {
  return new Intl.DateTimeFormat(lang === 'de' ? 'de-DE' : 'en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  }).format(new Date(iso))
}
