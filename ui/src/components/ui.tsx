import { useEffect, useRef, type ButtonHTMLAttributes, type ReactNode } from 'react'
import type { Tone } from '../lib/readiness'

export const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(' ')

export function Card({ className, children }: { className?: string; children: ReactNode }) {
  return <section className={cx('rounded-card border border-border bg-app overflow-hidden', className)}>{children}</section>
}

type Variant = 'neutral' | 'primary' | 'danger'
const variants: Record<Variant, string> = {
  neutral: 'bg-interactive border-border-strong text-fg hover:bg-surface',
  primary: 'bg-publish border-transparent text-white hover:brightness-110',
  danger: 'bg-err border-transparent text-white hover:brightness-110',
}
export function Button({ variant = 'neutral', className, ...props }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }) {
  return <button type="button" {...props}
    className={cx('inline-flex min-h-11 items-center justify-center gap-2 rounded-btn border px-4 text-[15px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45', variants[variant], className)} />
}

export const toneColor: Record<Tone, string> = { ok: 'bg-ok', wait: 'bg-wait', err: 'bg-err', unknown: 'bg-fg-muted' }

export function Light({ tone, label, detail }: { tone: Tone; label: string; detail?: string | undefined }) {
  return (
    <div className="flex min-w-0 items-center gap-2" role="status" title={detail}>
      <span aria-hidden className={cx('size-2.5 shrink-0 rounded-full', toneColor[tone])} />
      <span className="text-[14px] text-fg-2">{label}</span>
    </div>
  )
}

export function Badge({ children }: { children: ReactNode }) {
  return <span className="rounded-md border border-border-strong bg-interactive px-2 py-0.5 text-[11px] font-medium uppercase tracking-wide text-fg-2">{children}</span>
}

export function Row({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-1.5 text-[14px]">
      <span className="text-fg-muted">{label}</span>
      <span className="text-right text-fg">{value}</span>
    </div>
  )
}

export function Dialog({ open, title, description, onClose, children }: {
  open: boolean; title: string; description: string; onClose: () => void; children: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) dialog.showModal()
    if (!open && dialog.open) dialog.close()
  }, [open])
  return (
    <dialog ref={ref} onClose={onClose} onCancel={onClose}
      className="m-auto w-[min(92vw,420px)] rounded-card border border-border-strong bg-app p-5 text-fg backdrop:bg-black/70">
      <h2 className="text-[18px] font-semibold">{title}</h2>
      <p className="mt-2 text-[14px] text-fg-2">{description}</p>
      <div className="mt-5 flex justify-end gap-2">{children}</div>
    </dialog>
  )
}

export function TechnicalDetails({ title = 'Technical details', children }: { title?: string; children: ReactNode }) {
  return (
    <details className="group border-t border-border px-4 py-3 text-[13px]">
      <summary className="flex min-h-8 cursor-pointer list-none items-center text-fg-2 marker:hidden">{title}</summary>
      <div className="mt-2 text-fg-2">{children}</div>
    </details>
  )
}

export function Pre({ value }: { value: unknown }) {
  return <pre className="max-h-64 overflow-auto rounded-btn bg-page p-3 font-mono text-[12px] text-fg-2 whitespace-pre-wrap">{JSON.stringify(value, null, 2)}</pre>
}
