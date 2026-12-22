/**
 * Executive Dashboard (landing page).
 *
 * DATA FLOW
 *   GET /api/dashboard/summary -> a roll-up of Engines 1-3 + data quality.
 *   The backend performs no new calculations for this page, so every number
 *   here matches the detail pages. Cards link to those pages via `navigate`.
 *
 * READING ORDER (top to bottom = executive priority)
 *   1. Overall status, with the rule that produced it.
 *   2. KPI tiles.
 *   3. The decision needed now (emerging risk) + the largest chronic shortfall.
 *   4. Product x warehouse risk matrix, and prioritised alerts.
 *   5. Network demand trend and supplier summary.
 */
import { Bar, BarChart, CartesianGrid, Cell, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import {
  AlertOctagon, ArrowRight, BrainCircuit, Boxes, CheckCircle2, Gauge, Package, ShieldAlert, Truck, Warehouse,
} from 'lucide-react'
import { api } from '../services/api'
import { useApi } from '../hooks/useApi'
import { Badge, Card, ErrorBox, Loading, Stat } from '../components/ui'
import { COLORS, RISK_TONE, axisProps, shortDate } from '../utils/chartTheme'
import { num, pct, units } from '../utils/format'

const STATUS_STYLE = {
  critical: 'bg-red-600 text-white',
  'at risk': 'bg-orange-500 text-white',
  watch: 'bg-amber-400 text-slate-900',
  stable: 'bg-emerald-600 text-white',
}
// Risk-matrix cell colours (status palette, always paired with a text label).
const CELL_STYLE = {
  critical: 'bg-red-50 text-red-800 ring-red-200',
  high: 'bg-orange-50 text-orange-800 ring-orange-200',
  medium: 'bg-amber-50 text-amber-900 ring-amber-200',
  low: 'bg-emerald-50 text-emerald-800 ring-emerald-200',
}
const SEV_TONE = { critical: 'critical', warning: 'warning', info: 'info' }

function LinkButton({ onClick, children }) {
  return (
    <button onClick={onClick} className="flex items-center gap-1 text-xs font-medium text-blue-700 hover:underline">
      {children} <ArrowRight className="h-3.5 w-3.5" />
    </button>
  )
}

/** 10 products x 3 warehouses: risk level + the number behind it. */
function RiskMatrix({ products, navigate }) {
  const whs = products[0]?.cells.map((c) => c.warehouse_id) ?? []
  return (
    <table className="w-full text-xs">
      <thead className="text-slate-500"><tr>
        <th className="pb-2 text-left font-medium">Product</th>
        {whs.map((w) => <th key={w} className="pb-2 font-medium">{w}</th>)}
        <th className="pb-2 pl-2 text-right font-medium">Short (7 d)</th>
      </tr></thead>
      <tbody>
        {products.map((p) => (
          <tr key={p.product_id}>
            <td className="py-1 pr-2 font-medium text-slate-900">
              {p.product_id} {p.is_surging && <span className="ml-1 rounded bg-red-100 px-1 text-[10px] text-red-700">surge</span>}
            </td>
            {p.cells.map((c) => (
              <td key={c.warehouse_id} className="p-1">
                <button onClick={() => navigate('inventory')}
                  title={`${p.product_id} @ ${c.warehouse_id}: ${c.risk_level} risk, on hand ${units(c.on_hand)}, `
                    + `${c.days_of_cover == null ? 'no demand' : num(c.days_of_cover, 1) + ' days cover'}, shortfall ${units(c.shortfall)}`
                    + (c.emerging_score ? `, emerging score ${c.emerging_score}` : '')}
                  className={`w-full rounded-md px-2 py-1.5 text-center ring-1 ring-inset ${CELL_STYLE[c.risk_level]}`}>
                  <div className="font-semibold capitalize">{c.risk_level}{c.emerging_score >= 8 ? ' ⚑' : ''}</div>
                  <div className="text-[10px] opacity-80">
                    {c.shortfall > 0 ? `${units(c.shortfall)} short` : `${c.days_of_cover == null ? '–' : num(c.days_of_cover, 1)} d cover`}
                  </div>
                </button>
              </td>
            ))}
            <td className="py-1 pl-2 text-right tabular-nums font-medium">{p.shortfall > 0 ? units(p.shortfall) : '–'}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function WeeklyDemand({ weeks }) {
  const data = weeks.map((w) => ({ ...w, label: w.kind === 'forecast' ? `Next wk` : shortDate(w.week_ending) }))
  return (
    <div className="h-60">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 20, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid stroke={COLORS.grid} vertical={false} />
          <XAxis dataKey="label" {...axisProps} />
          <YAxis {...axisProps} width={48} />
          <Tooltip formatter={(v, n, item) => [units(v), item.payload.kind === 'forecast' ? 'Base forecast' : 'Customer orders']}
            labelFormatter={(l, items) => (items?.[0]?.payload.kind === 'forecast'
              ? `Forecast week to ${items[0].payload.week_ending} (planning: ${units(items[0].payload.planning)})`
              : `Week ending ${items?.[0]?.payload.week_ending ?? l}`)}
            contentStyle={{ fontSize: 12, borderRadius: 8 }} />
          <Bar dataKey="orders" radius={[4, 4, 0, 0]} maxBarSize={36} isAnimationActive={false}>
            {data.map((d) => <Cell key={d.week_ending} fill={d.kind === 'forecast' ? COLORS.series2 : COLORS.series1} />)}
            <LabelList dataKey="orders" position="top" formatter={(v) => units(v)} style={{ fontSize: 10, fill: COLORS.inkSecondary }} />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

export default function DashboardPage({ navigate = () => {} }) {
  const { data: d, loading, error } = useApi(() => api.dashboard(), [])
  if (loading) return <Loading label="Building the executive summary…" />
  if (error) return <ErrorBox message={error} />
  const rl = d.counts.risk_levels
  const sup = d.supplier_summary

  return (
    <div className="space-y-5">
      {/* ---- 1. Overall status ---- */}
      <div className="flex flex-wrap items-center gap-4 rounded-xl border border-slate-200 bg-white px-5 py-4 shadow-sm">
        <span className={`rounded-lg px-3 py-1.5 text-sm font-bold uppercase tracking-wide ${STATUS_STYLE[d.status]}`}>{d.status}</span>
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium text-slate-900">Supply chain status for {d.horizon_start} → {d.horizon_end}</div>
          <div className="text-xs text-slate-600">{d.status_reason} Data as of {d.as_of_date}.</div>
        </div>
      </div>

      {/* ---- 2. KPI tiles ---- */}
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-6">
        <Stat label="Products monitored" value={d.counts.products} caption={`${d.counts.locations} product-warehouse locations`} icon={Boxes} />
        <Stat label="Warehouses" value={d.counts.warehouses} caption="NORTH · SOUTH · WEST" icon={Warehouse} />
        <Stat label="Products at risk" value={`${d.counts.products_at_risk} / ${d.counts.products}`} caption="With a high or critical location" tone="critical" icon={AlertOctagon} />
        <Stat label="Locations by risk" value={`${rl.critical} · ${rl.high} · ${rl.medium}`} caption="critical · high · medium" tone="warning" icon={Package} />
        <Stat label="Supplier risk" value={`${sup.by_level.high.length} high`} caption={`${sup.by_level.high.join(', ') || 'none'}; ${sup.by_level.medium.length} medium; on-time ${pct(sup.on_time_rate, 0)}`} icon={Truck} />
        <Stat label="Forecast error" value={pct(d.forecast.wape)} caption={`WAPE daily (${pct(d.forecast.wape_weekly)} weekly), ${d.forecast.model}`} icon={Gauge} />
      </div>

      {/* ---- 3. Decision needed + largest shortfall ---- */}
      <div className="grid gap-5 xl:grid-cols-3">
        {d.decision && (
          <Card className="xl:col-span-2" title={`Decision needed before ${d.decision.deadline}: ${d.decision.product_id}`}
            subtitle={`Most urgent EMERGING risk, centred on ${d.decision.warehouse_id} (triage score ${d.decision.score}). `
              + (d.decision.shortfall > 0 ? `${units(d.decision.shortfall)} units projected short this week.`
                : `Not projected short this week (${num(d.decision.days_of_cover, 1)} days of cover at ${d.decision.warehouse_id}), but supply is uncertain.`)}
            actions={<LinkButton onClick={() => navigate('ask')}>Ask the planner assistant</LinkButton>}>
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <div className="mb-1.5 text-xs font-medium uppercase tracking-wide text-slate-500">Why it is flagged</div>
                <ul className="space-y-1.5 text-sm">
                  {d.decision.drivers.map((x) => (
                    <li key={x.driver} className="text-slate-700"><b>{x.driver}.</b> <span className="text-slate-600">{x.evidence}</span>
                      <span className="ml-1 text-[10px] text-slate-400">[{x.sources.join(', ')}]</span></li>
                  ))}
                </ul>
              </div>
              <div>
                <div className="mb-1.5 text-xs font-medium uppercase tracking-wide text-slate-500">Options, in order</div>
                <ol className="space-y-1.5 text-sm">
                  {d.decision.options.map((o, i) => (
                    <li key={i} className="flex gap-2 text-slate-700">
                      <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-slate-900 text-[10px] font-semibold text-white">{i + 1}</span>
                      <span>{o.title} {o.requires_approval && <Badge tone="high">needs approval</Badge>}</span>
                    </li>
                  ))}
                </ol>
                <div className="mt-3 flex gap-4"><LinkButton onClick={() => navigate('inventory')}>Transfers & scenarios</LinkButton><LinkButton onClick={() => navigate('suppliers')}>Supplier options</LinkButton></div>
              </div>
            </div>
          </Card>
        )}
        {d.largest_shortfall && (
          <Card title={`Largest shortfall: ${d.largest_shortfall.product_id}`} subtitle="Chronic gap, ranked by units short in the EXPECTED scenario."
            actions={<LinkButton onClick={() => navigate('inventory')}>Details</LinkButton>}>
            <div className="text-3xl font-semibold text-red-700 tabular-nums">{units(d.largest_shortfall.shortfall)} <span className="text-base font-normal text-slate-500">units short</span></div>
            <p className="mt-2 text-sm text-slate-700">At {d.largest_shortfall.locations.join(', ')}. Still {units(d.largest_shortfall.best_case_shortfall)} units short in the best case.</p>
            <p className="mt-2 text-xs text-slate-500">A different product from the emerging risk: one ranking measures size, the other measures urgency of change.</p>
          </Card>
        )}
      </div>

      {/* ---- 4. Risk matrix + alerts ---- */}
      <div className="grid gap-5 xl:grid-cols-2">
        <Card title="Risk matrix · next 7 days" subtitle="Risk level per product and warehouse (planning demand, expected supply). ⚑ = emerging-risk score 8+. Hover for detail.">
          <RiskMatrix products={d.products} navigate={navigate} />
        </Card>
        <Card title="Important alerts" subtitle="Prioritised across all engines. Click to open the detail page.">
          <ul className="divide-y divide-slate-100">
            {d.alerts.map((a, i) => (
              <li key={i}>
                <button onClick={() => navigate(a.page)} className="flex w-full items-start gap-3 py-2.5 text-left hover:bg-slate-50">
                  <div className="w-16 shrink-0 pt-0.5"><Badge tone={SEV_TONE[a.severity]}>{a.severity}</Badge></div>
                  <div className="min-w-0 flex-1 text-sm">
                    <div className="font-medium text-slate-900">{a.title}</div>
                    <div className="text-xs text-slate-600">{a.detail}</div>
                  </div>
                  <ArrowRight className="mt-1 h-4 w-4 shrink-0 text-slate-300" />
                </button>
              </li>
            ))}
          </ul>
        </Card>
      </div>

      {/* ---- 5. Demand trend + suppliers ---- */}
      <div className="grid gap-5 xl:grid-cols-3">
        <Card className="xl:col-span-2" title="Network demand: customer orders per week, all products"
          subtitle="Last 8 weeks (blue) and next week's base forecast (orange). Weeks end on the as-of weekday."
          actions={<LinkButton onClick={() => navigate('forecast')}>Forecast details</LinkButton>}>
          <WeeklyDemand weeks={d.weekly_demand} />
        </Card>
        <Card title="Suppliers" actions={<LinkButton onClick={() => navigate('suppliers')}>Scorecard</LinkButton>}>
          <ul className="space-y-2 text-sm">
            {['high', 'medium', 'low'].map((lvl) => (
              <li key={lvl} className="flex items-center gap-2">
                <Badge tone={{ high: 'critical', medium: 'warning', low: 'ok' }[lvl]}>{lvl} risk</Badge>
                <span className="text-slate-700">{sup.by_level[lvl].join(', ') || 'none'}</span>
              </li>
            ))}
            <li className="flex items-center gap-2 pt-1 text-slate-700"><ShieldAlert className="h-4 w-4 text-red-600" />{sup.critical_alerts} critical supplier notice(s)</li>
            {sup.deteriorating.length > 0 && <li className="text-slate-700">Deteriorating on-time: {sup.deteriorating.join(', ')}</li>}
            <li className="flex items-center gap-2 text-slate-500"><CheckCircle2 className="h-4 w-4" />All-supplier on-time rate {pct(sup.on_time_rate)}</li>
            <li className="pt-2"><button onClick={() => navigate('ask')} className="flex items-center gap-2 rounded-lg bg-slate-900 px-3 py-2 text-xs font-medium text-white hover:bg-slate-800">
              <BrainCircuit className="h-4 w-4" /> Ask: which product is most at risk?</button></li>
          </ul>
        </Card>
      </div>
    </div>
  )
}
