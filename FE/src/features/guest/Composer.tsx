import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { ArrowUp } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { t, type Lang } from '@/lib/i18n'

type Props = {
  lang: Lang
  /** Texts with a send still in flight; the same text is not sent twice at once. */
  pendingTexts: string[]
  onSend: (text: string) => void
}

export function Composer({ lang, pendingTexts, onSend }: Props) {
  const [text, setText] = useState('')
  const ref = useRef<HTMLTextAreaElement>(null)
  const trimmed = text.trim()
  const blocked = !trimmed || pendingTexts.includes(trimmed)

  useEffect(() => {
    // Autofocus only where a physical keyboard is likely; on phones it would open the keyboard unasked.
    if (window.matchMedia('(min-width: 768px)').matches) ref.current?.focus()
  }, [])

  const submit = () => {
    if (blocked) return
    onSend(trimmed)
    setText('')
  }

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      submit()
    }
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault()
        submit()
      }}
      className="border-t border-border bg-background px-4 pt-3 pb-[max(1rem,env(safe-area-inset-bottom))]"
    >
      <label htmlFor="guest-message" className="sr-only">
        {t(lang, 'chat.label')}
      </label>
      <div className="flex items-end gap-2">
        <textarea
          id="guest-message"
          ref={ref}
          rows={1}
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={onKeyDown}
          placeholder={t(lang, 'chat.placeholder')}
          className="t-sans-14 max-h-36 min-h-11 flex-1 resize-none rounded-md bg-input px-3 py-2.5 text-foreground outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring [field-sizing:content]"
        />
        <Button
          type="submit"
          variant="primary"
          aria-label={t(lang, 'chat.send')}
          disabled={blocked}
          className="size-11 shrink-0 px-0"
        >
          <ArrowUp aria-hidden className="size-5" />
        </Button>
      </div>
    </form>
  )
}
