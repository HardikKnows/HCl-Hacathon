/**
 * Supplier Intelligence page (Engine 3).
 *
 * DATA FLOW
 *   GET /api/suppliers/risk                         scorecard, alerts, contradiction checks
 *   GET /api/suppliers/comparison?product_id&quantity  alternatives + recommendations
 *
 * SECTIONS
 *   1. KPI tiles (all-supplier benchmarks).
 *   2. Delayed-supplier alerts from CURRENT notices, stuck POs and trends.
 *   3. Scorecard: on-time chart + table; click a row for risk reasons and documents.
 *   4. Alternative supplier comparison for one product, with deadline feasibility.
 *   5. Evidence-backed recommendations (fact / estimate / assumption tags).
 *   6. Where the brief, documents and data agree or disagree.
 *
 * All numbers come from the Python engine; this file only formats them.
 */
import { useState } from 'react'
import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import {
  AlertTriangle, ArrowDownRight, ArrowUpRight, Bell, CheckCircle2, ChevronDown, ChevronRight,
  FileText, Info, Minus, ShieldAlert, Truck, XCircle,
} from 'lucide-react'
import { api } from '../services/api'
import { useApi } from '../hooks/useApi'
import { Badge, Card, ErrorBox, Loading, Select, Stat } from '../components/ui'
import { COLORS, axisProps, shortDate } from '../utils/chartTheme'
import { num, pct, units } from '../utils/format'

const SEV_TONE = { critical: 'critical', warning: 'warning', info: 'info' }
const RISK_TONE = { high: 'critical', medium: 'warning', low: 'ok' }
const MEET_TONE = { likely: 'ok', unlikely: 'warning', 'possible, not confirmed': 'warning', no: 'critical' }
const AVAIL_TONE = { normal: 'ok', advisory: 'warning', disrupted: 'critical', 'emergency offer (unconfirmed)': 'warning' }
const KIND_STYLE = {
  fact: 'bg-slate-100 text-slate-700',
  estimate: 'bg-sky-100 text-sky-800',
  assumption: 'bg-amber-100 text-amber-900',
}

function Trend({ t }) {
  if (t === 'deteriorating') return <span className="flex items-center gap-1 text-red-700"><ArrowDownRight className="h-3.5 w-3.5" />worse</span>
  if (t === 'improving') return <span className="flex items-center gap-1 text-emerald-700"><ArrowUpRight className="h-3.5 w-3.5" />better</span>
  return <span className="flex items-center gap-1 text-slate-500"><Minus className="h-3.5 w-3.5" />{t}</span>
}

// ---------------------------------------------------------------------------
// Alerts
// ---------------------------------------------------------------------------

function Alerts({ alerts }) {
  return (
    <Card title="Delayed-supplier alerts" subtitle="From CURRENT supplier notices, outstanding POs and on-time trends. Superseded notices never raise alerts.">
      <ul className="divide-y divide-slate-100">
        {alerts.map((a, i) => (
          <li key={i} className="flex items-start gap-3 py-2.5">
            <div className="w-16 shrink-0 pt-0.5"><Badge tone={SEV_TONE[a.severity]}>{a.severity}</Badge></div>
            <div className="min-w-0 flex-1 text-sm">
              <div className="font-medium text-slate-900">{a.title} {a.doc_id && <span className="text-xs font-normal text-slate-500">[{a.doc_id}]</span>}</div>
              <div className="text-xs text-slate-600">{a.detail}</div>
              {a.affected_pos.length > 0 && (
                <div className="mt-1 flex flex-wrap gap-1">
                  {a.affected_pos.map((p) => (
                    <span key={p.po_id} className="rounded bg-red-50 px-1.5 py-0.5 text-[11px] text-red-800 ring-1 ring-red-200">
                      {p.po_id} · {p.product_id} → {p.warehouse_id} · {p.units} u · promised {p.promised_date} · {p.status}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </li>
        ))}
      </ul>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Scorecard
// ---------------------------------------------------------------------------

function OnTimeChart({ suppliers, fleet }) {
  const data = [...suppliers].sort((a, b) => b.on_time_rate - a.on_time_rate)
    .map((s) => ({ id: s.supplier_id, rate: s.on_time_rate, risk: s.risk_level }))
  return (
    <div className="h-56">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} layout="vertical" margin={{ top: 20, right: 24, bottom: 0, left: 0 }}>
          <CartesianGrid stroke={COLORS.grid} horizontal={false} />
          <XAxis type="number" domain={[0, 1]} tickFormatter={(v) => `${Math.round(v * 100)}%`} {...axisProps} />
          <YAxis type="category" dataKey="id" width={44} {...axisProps} />
          <Tooltip formatter={(v) => [pct(v), 'On-time rate']} contentStyle={{ fontSize: 12, borderRadius: 8 }} />
          <ReferenceLine x={fleet.on_time_rate} stroke={COLORS.inkSecondary} strokeDasharray="4 3"
            label={{ value: `All suppliers ${pct(fleet.on_time_rate, 0)}`, position: 'top', fontSize: 10, fill: COLORS.inkSecondary }} />
          <Bar dataKey="rate" radius={[0, 4, 4, 0]} maxBarSize={18} isAnimationActive={false}>
            {data.map((d) => <Cell key={d.id} fill={COLORS.series1} />)}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

function Scorecard({ data }) {
  const [open, setOpen] = useState('S201')
  const cols = [
    ['On time', (s) => pct(s.on_time_rate, 0)],
    ['Avg delay', (s) => `${num(s.avg_delay_days, 1)} d`],
    ['1-in-10 delay', (s) => `${num(s.p90_delay_days, 0)} d`],
    ['Fill rate', (s) => pct(s.unit_fill_rate)],
    ['Lead (median / promised)', (s) => `${num(s.median_lead_days, 0)} / ${num(s.avg_promised_lead_days, 1)} d`],
    ['Cost index', (s) => `${num(s.cost_index, 2)}×`],
    ['Overdue / unconf.', (s) => `${s.overdue_pos} / ${s.unconfirmed_pos}`],
  ]
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-xs text-slate-500"><tr>
          <th className="pb-2 text-left font-medium">Supplier</th>
          <th className="pb-2 pl-3 text-left font-medium">Risk</th>
          {cols.map(([h]) => <th key={h} className="pb-2 pl-4 text-right font-medium">{h}</th>)}
          <th className="pb-2 pl-4 text-left font-medium">Trend (30 d)</th>
        </tr></thead>
        <tbody className="tabular-nums">
          {data.suppliers.map((s) => (
            <SupplierRow key={s.supplier_id} s={s} cols={cols} open={open === s.supplier_id}
              toggle={() => setOpen(open === s.supplier_id ? null : s.supplier_id)} />
          ))}
          <tr className="border-t-2 border-slate-200 text-slate-500">
            <td className="py-2 text-xs font-medium">All suppliers</td><td />
            <td className="py-2 pl-4 text-right">{pct(data.fleet.on_time_rate, 0)}</td>
            <td className="py-2 pl-4 text-right">{num(data.fleet.avg_delay_days, 1)} d</td>
            <td className="py-2 pl-4 text-right">{num(data.fleet.p90_delay_days, 0)} d</td>
            <td className="py-2 pl-4 text-right">{pct(data.fleet.unit_fill_rate)}</td>
            <td className="py-2 pl-4 text-right">{num(data.fleet.median_lead_days, 0)} / {num(data.fleet.avg_promised_lead_days, 1)} d</td>
            <td colSpan={3} />
          </tr>
        </tbody>
      </table>
    </div>
  )
}

function SupplierRow({ s, cols, open, toggle }) {
  return (
    <>
      <tr onClick={toggle} className={`cursor-pointer border-t border-slate-100 hover:bg-slate-50 ${open ? 'bg-slate-50' : ''}`}>
        <td className="py-2 font-medium text-slate-900">
          <span className="flex items-center gap-1">{open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}{s.supplier_id}</span>
        </td>
        <td className="py-2 pl-3"><Badge tone={RISK_TONE[s.risk_level]}>{s.risk_level} · {s.risk_points}</Badge></td>
        {cols.map(([h, f]) => <td key={h} className="py-2 pl-4 text-right">{f(s)}</td>)}
        <td className="py-2 pl-4 text-xs"><Trend t={s.trend} /></td>
      </tr>
      {open && (
        <tr className="bg-slate-50">
          <td colSpan={cols.length + 3} className="px-6 pb-4 pt-1">
            <div className="grid gap-4 text-xs md:grid-cols-2">
              <div>
                <div className="mb-1 font-medium uppercase tracking-wide text-slate-500">Why this risk level</div>
                {s.risk_items.length === 0 ? <p className="text-slate-500">No risk signals.</p> : (
                  <ul className="space-y-1">{s.risk_items.map((i, k) => (
                    <li key={k} className="flex gap-2"><span className="w-6 shrink-0 rounded bg-white text-center font-semibold ring-1 ring-slate-200">+{i.points}</span>{i.reason}</li>
                  ))}</ul>
                )}
                <p className="mt-2 text-slate-500">
                  Recent on-time {pct(s.recent_on_time_rate, 0)} (n={s.recent_n}) vs earlier {pct(s.prior_on_time_rate, 0)} (n={s.prior_n}).
                  Late orders average {num(s.avg_delay_when_late, 1)} days late; worst {num(s.max_delay_days, 0)} days.
                </p>
              </div>
              <div>
                <div className="mb-1 font-medium uppercase tracking-wide text-slate-500">Supplier communications</div>
                {s.current_documents.length === 0 && s.superseded_documents.length === 0 && <p className="text-slate-500">None.</p>}
                <ul className="space-y-1.5">
                  {s.current_documents.map((d) => (
                    <li key={d.doc_id} className="flex gap-2"><FileText className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <span><b>{d.doc_id}</b> ({d.effective_date}, current) {d.text} {d.signals.length > 0 && <i className="text-slate-500">[{d.signals.join(', ')}]</i>}</span></li>
                  ))}
                  {s.superseded_documents.map((d) => (
                    <li key={d.doc_id} className="flex gap-2 text-slate-400 line-through decoration-slate-300"><FileText className="h-3.5 w-3.5 shrink-0" />
                      <span><b>{d.doc_id}</b> ({d.effective_date}, SUPERSEDED: not a current commitment) {d.text}</span></li>
                  ))}
                </ul>
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

// ---------------------------------------------------------------------------
// Comparison + recommendations
// ---------------------------------------------------------------------------

function Comparison({ c }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-xs text-slate-500"><tr className="text-left">
          <th className="pb-2 font-medium">Supplier</th>
          <th className="pb-2 pl-3 font-medium">Availability</th>
          <th className="pb-2 pl-3 text-right font-medium">Unit cost</th>
          {c.quantity ? <th className="pb-2 pl-3 text-right font-medium">Cost for {units(c.quantity)} u (premium)</th> : null}
          <th className="pb-2 pl-3 font-medium">Arrival if ordered {shortDate(c.order_date)}</th>
          <th className="pb-2 pl-3 font-medium">By {shortDate(c.deadline)}?</th>
          <th className="pb-2 pl-3 text-right font-medium">{c.product_id} on time (n)</th>
          <th className="pb-2 pl-3 text-right font-medium">Share of {c.product_id}</th>
        </tr></thead>
        <tbody className="divide-y divide-slate-100 align-top tabular-nums">
          {c.suppliers.map((r) => (
            <tr key={r.supplier_id}>
              <td className="py-2 font-medium text-slate-900">{r.supplier_id}<div className="text-[11px] font-normal text-slate-500">risk {r.supplier_risk_level}</div></td>
              <td className="py-2 pl-3"><Badge tone={AVAIL_TONE[r.availability]}>{r.availability}</Badge>
                {r.notes.length > 0 && <div className="mt-1 max-w-xs text-[11px] text-slate-500">{r.notes.join(' ')}</div>}</td>
              <td className="py-2 pl-3 text-right">₹{num(r.unit_cost, 1)}{r.premium_pct > 0 && <div className="text-[11px] text-red-700">+{pct(r.premium_pct, 0)}</div>}</td>
              {c.quantity ? <td className="py-2 pl-3 text-right">₹{units(r.total_cost)}<div className="text-[11px] text-slate-500">₹{units(r.premium_cost)}</div></td> : null}
              <td className="py-2 pl-3 text-xs">{shortDate(r.earliest_arrival)} – {shortDate(r.typical_arrival)}
                <div className="text-[11px] text-slate-500">{r.arrival_basis === 'stated range' ? 'range stated by supplier' : 'earliest = fastest 10%, then median lead time'}</div></td>
              <td className="py-2 pl-3"><Badge tone={MEET_TONE[r.can_meet_deadline]}>{r.can_meet_deadline}</Badge></td>
              <td className="py-2 pl-3 text-right">{pct(r.product_on_time_rate, 0)} <span className="text-xs text-slate-500">({r.product_delivered_n}{r.small_sample ? ', small' : ''})</span></td>
              <td className="py-2 pl-3 text-right">{pct(r.volume_share, 1)}<div className="text-[11px] text-slate-500">last 30 d {pct(r.recent_volume_share, 0)}</div></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Recommendations({ recs }) {
  return (
    <ol className="space-y-3">
      {recs.map((r, i) => (
        <li key={i} className="rounded-xl border border-slate-200 p-4">
          <div className="flex flex-wrap items-center gap-2">
            <span className="grid h-6 w-6 place-items-center rounded-full bg-slate-900 text-xs font-semibold text-white">{i + 1}</span>
            <span className="font-medium text-slate-900">{r.title}</span>
            {r.requires_approval && <Badge tone="high">needs human approval (DOC-017)</Badge>}
          </div>
          <p className="mt-2 text-sm text-slate-700">{r.action}</p>
          <ul className="mt-2 space-y-1">
            {r.evidence.map((e, k) => (
              <li key={k} className="flex gap-2 text-xs text-slate-600">
                <span className={`h-fit shrink-0 rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${KIND_STYLE[e.kind]}`}>{e.kind}</span>{e.text}
              </li>
            ))}
          </ul>
          <div className="mt-2 text-[11px] text-slate-500">Sources: {r.sources.join(', ')}</div>
        </li>
      ))}
    </ol>
  )
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function SupplierPage() {
  const risk = useApi(() => api.supplierRisk(), [])
  const products = useApi(() => api.products(), [])
  const [product, setProduct] = useState(new URLSearchParams(window.location.search).get('product') || 'P101')
  const [qtyInput, setQtyInput] = useState('')
  const [qty, setQty] = useState(null)
  const cmp = useApi(() => api.supplierComparison(product, qty), [product, qty])

  if (risk.loading) return <Loading label="Scoring suppliers…" />
  if (risk.error) return <ErrorBox message={risk.error} />
  const r = risk.data

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
        <Stat label="Suppliers monitored" value={r.suppliers.length} caption={`${r.fleet.delivered_pos} delivered POs analysed`} icon={Truck} />
        <Stat label="On-time rate (all)" value={pct(r.fleet.on_time_rate)} caption="Delivered on or before promised date" />
        <Stat label="Avg delay (all)" value={`${num(r.fleet.avg_delay_days, 1)} days`} caption={`1 in 10 orders ${num(r.fleet.p90_delay_days, 0)}+ days late`} />
        <Stat label="Fill rate (all)" value={pct(r.fleet.unit_fill_rate)} caption="Units delivered / ordered" />
        <Stat label="High-risk suppliers" value={r.suppliers.filter((s) => s.risk_level === 'high').length}
          caption={r.suppliers.filter((s) => s.risk_level === 'high').map((s) => s.supplier_id).join(', ') || 'none'} tone="critical" icon={ShieldAlert} />
      </div>

      <Alerts alerts={r.alerts} />

      <div className="grid gap-5 xl:grid-cols-3">
        <Card title="On-time delivery rate" subtitle="Delivered POs only. Dashed line = all suppliers combined.">
          <OnTimeChart suppliers={r.suppliers} fleet={r.fleet} />
        </Card>
        <Card title="Supplier scorecard" subtitle="Sorted by risk score. Click a supplier for its risk reasons and communications." className="xl:col-span-2">
          <Scorecard data={r} />
        </Card>
      </div>

      {/* ---- Alternative supplier comparison ---- */}
      <div className="flex flex-wrap items-end gap-4 border-t border-slate-200 pt-5">
        <Select label="Product" value={product} onChange={setProduct} options={(products.data ?? []).map((p) => ({ value: p, label: p }))} />
        <label className="flex items-center gap-2 text-sm text-slate-600">
          Units to source (optional)
          <input type="number" min="0" value={qtyInput} onChange={(e) => setQtyInput(e.target.value)}
            className="w-24 rounded-lg border border-slate-300 px-2 py-1.5 text-sm shadow-sm" placeholder="units" />
        </label>
        <button onClick={() => setQty(Number(qtyInput) > 0 ? Number(qtyInput) : null)}
          className="rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700">Calculate cost</button>
        {qty && <span className="text-xs text-slate-500">Costs shown for {units(qty)} units (planner input).</span>}
      </div>

      {cmp.error && <ErrorBox message={cmp.error} />}
      {cmp.loading && !cmp.data && <Loading label="Comparing suppliers…" />}
      {cmp.data && (
        <>
          <Card title={`Alternative supplier comparison · ${cmp.data.product_id}`}
            subtitle={`Standard price ₹${num(cmp.data.standard_cost, 1)}. A new order placed ${cmp.data.order_date}; customer deadline ${cmp.data.deadline}.`}>
            <Comparison c={cmp.data} />
          </Card>
          <Card title={`Sourcing recommendations · ${cmp.data.product_id}`}
            subtitle="Generated by rules in Python from the figures above and the current documents. Tags show what is a fact, an estimate or an assumption.">
            <Recommendations recs={cmp.data.recommendations} />
          </Card>
        </>
      )}

      <div className="grid gap-5 xl:grid-cols-2">
        <Card title="Brief vs documents vs data" subtitle="Contradictions are reported, not hidden; consistent facts are listed as checked.">
          <ul className="space-y-2 text-sm">
            {r.contradictions.map((c, i) => (
              <li key={i} className="flex gap-2">
                {c.status === 'consistent' ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" /> : <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />}
                <span><b>{c.topic}.</b> {c.detail} <span className="text-xs text-slate-500">[{c.sources.join(', ')}]</span></span>
              </li>
            ))}
          </ul>
        </Card>
        <Card title="Assumptions">
          <ul className="space-y-1.5 text-sm text-slate-700">
            {r.assumptions.map((a, i) => <li key={i} className="flex gap-2"><Info className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />{a}</li>)}
          </ul>
        </Card>
      </div>
    </div>
  )
}
