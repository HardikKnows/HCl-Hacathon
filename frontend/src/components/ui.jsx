/**
 * Small shared UI building blocks used by every page.
 *
 * Keeping these in one file gives the whole dashboard a consistent look:
 * the same card style, the same loading spinner and the same error box.
 */
import { AlertTriangle, Loader2 } from 'lucide-react'

/** White rounded panel with an optional title row and right-side actions. */
export function Card({ title, subtitle, actions, children, className = '' }) {
  return (
    <section className={`rounded-xl border border-slate-200 bg-white shadow-sm ${className}`}>
      {(title || actions) && (
        <header className="flex items-start justify-between gap-4 border-b border-slate-100 px-5 py-3.5">
          <div>
            {title && <h2 className="text-sm font-semibold text-slate-900">{title}</h2>}
            {subtitle && <p className="mt-0.5 text-xs text-slate-500">{subtitle}</p>}
          </div>
          {actions}
        </header>
      )}
      <div className="p-5">{children}</div>
    </section>
  )
}

/** Centered spinner shown while an API call is in flight. */
export function Loading({ label = 'Loading…' }) {
  return (
    <div className="flex items-center justify-center gap-2 py-16 text-sm text-slate-500">
      <Loader2 className="h-4 w-4 animate-spin" /> {label}
    </div>
  )
}

/** Red box shown when an API call fails, with the backend's message. */
export function ErrorBox({ message }) {
  return (
    <div className="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
      <span>{message}</span>
    </div>
  )
}

/**
 * Coloured pill for a status/severity value.
 * tone: "critical" | "high" | "warning" | "medium" | "ok" | "low" | "info" | "neutral"
 */
const TONES = {
  critical: 'bg-red-100 text-red-800 ring-red-200',
  high: 'bg-orange-100 text-orange-800 ring-orange-200',
  warning: 'bg-amber-100 text-amber-800 ring-amber-200',
  medium: 'bg-amber-100 text-amber-800 ring-amber-200',
  ok: 'bg-emerald-100 text-emerald-800 ring-emerald-200',
  low: 'bg-emerald-100 text-emerald-800 ring-emerald-200',
  info: 'bg-sky-100 text-sky-800 ring-sky-200',
  neutral: 'bg-slate-100 text-slate-700 ring-slate-200',
}
export function Badge({ tone = 'neutral', children }) {
  return (
    <span className={`inline-flex h-fit items-center whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset ${TONES[tone] || TONES.neutral}`}>
      {children}
    </span>
  )
}

/** Single KPI tile: label on top, big number, optional caption below. */
export function Stat({ label, value, caption, icon: Icon, tone = 'neutral' }) {
  const accent = {
    critical: 'text-red-600', warning: 'text-amber-600', ok: 'text-emerald-600', neutral: 'text-slate-900',
  }[tone] || 'text-slate-900'
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex items-center justify-between text-xs font-medium uppercase tracking-wide text-slate-500">
        {label}
        {Icon && <Icon className="h-4 w-4 text-slate-400" />}
      </div>
      <div className={`mt-2 text-2xl font-semibold tabular-nums ${accent}`}>{value}</div>
      {caption && <div className="mt-1 text-xs text-slate-500">{caption}</div>}
    </div>
  )
}

/** Labelled dropdown used for product / warehouse / basis selectors on every page. */
export function Select({ label, value, onChange, options }) {
  return (
    <label className="flex items-center gap-2 text-sm text-slate-600">
      {label}
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm text-slate-900 shadow-sm focus:border-blue-500 focus:outline-none"
      >
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </label>
  )
}
