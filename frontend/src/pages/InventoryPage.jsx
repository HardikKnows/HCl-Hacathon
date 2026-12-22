/**
 * Inventory Intelligence page (Engine 2: shortage).
 *
 * DATA FLOW
 *   demand basis + planner commitments
 *     -> GET  /api/shortages                (no commitments; cached on the server)
 *     -> POST /api/shortages/simulate       (with commitments)
 *     -> GET  /api/shortages/demo-scenarios (hypothetical presets, clearly labelled)
 *
 * LAYOUT (top to bottom)
 *   1. Controls: demand basis, customer-commitment input (default none).
 *   2. KPI tiles.
 *   3. Two separate rankings: largest shortfall vs most urgent emerging risk.
 *   4. Product/warehouse filters -> scenario comparison, stock-vs-demand chart,
 *      breakdown table, "why flagged" panel, open-PO table.
 *   5. Transfer recommendations with every feasibility check.
 *   6. All locations table, assumptions.
 *
 * Every number shown comes from the Python engine; the browser only lays it out.
 */
import { useMemo, useState } from 'react'
import {
  Bar, BarChart, CartesianGrid, ComposedChart, Legend, Line, ReferenceLine,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import {
  AlertOctagon, ArrowRight, CheckCircle2, FileText, FlaskConical, Info, Package, Truck, XCircle,
} from 'lucide-react'
import { api } from '../services/api'
import { useApi } from '../hooks/useApi'
import { Badge, Card, ErrorBox, Loading, Select, Stat } from '../components/ui'
import { COLORS, RISK_TONE, SCENARIO_COLORS, SCENARIO_LABELS, axisProps, shortDate } from '../utils/chartTheme'
import { num, units } from '../utils/format'

const SCENARIOS = ['confirmed', 'expected', 'best_case']
const legendText = (value) => <span style={{ color: COLORS.inkSecondary }}>{value}</span>
// Keep legends in scenario order instead of Recharts' default alphabetical sort.
const scenarioOrder = (item) => { const i = SCENARIOS.indexOf(item.dataKey); return i === -1 ? 99 : i }
/** Optional deep link: ?page=inventory&product=P103&warehouse=WH-WEST */
const urlParams = new URLSearchParams(window.location.search)

const CATEGORY_LABEL = {
  expected: 'Expected',
  beyond_horizon: 'After horizon',
  overdue: 'Overdue',
  unconfirmed: 'Unconfirmed',
  notice_affected: 'Delay notice',
}
const CATEGORY_TONE = { expected: 'ok', beyond_horizon: 'neutral', overdue: 'warning', unconfirmed: 'warning', notice_affected: 'critical' }
const TRANSFER_TONE = { recommended: 'ok', partial: 'warning', not_feasible: 'critical', no_source: 'neutral' }

// ---------------------------------------------------------------------------
// Commitment input
// ---------------------------------------------------------------------------

/**
 * Planner input for customer commitments. The dataset has NO order quantity
 * (DOC-012 gives none), so the default is "no commitments"; the demo preset is
 * labelled hypothetical everywhere it appears.
 */
function CommitmentPanel({ products, warehouses, commitments, setCommitments, demos, horizonEnd }) {
  const [p, setP] = useState('P101')
  const [w, setW] = useState('WH-WEST')
  const [q, setQ] = useState('')
  const add = () => {
    const qty = Number(q)
    if (!qty || qty <= 0) return
    setCommitments([...commitments, { product_id: p, warehouse_id: w, quantity: qty, label: 'Planner-entered commitment' }])
    setQ('')
  }
  return (
    <Card title="Customer commitments (planner input)"
      subtitle={`Not in the dataset: DOC-012 mentions a priority P101 order but no quantity. Default is none. Treated as extra demand due by ${horizonEnd ?? 'the horizon end'}.`}>
      <div className="flex flex-wrap items-end gap-3">
        <Select label="Product" value={p} onChange={setP} options={products.map((x) => ({ value: x, label: x }))} />
        <Select label="Warehouse" value={w} onChange={setW} options={warehouses.map((x) => ({ value: x, label: x }))} />
        <label className="flex items-center gap-2 text-sm text-slate-600">
          Quantity
          <input type="number" min="0" value={q} onChange={(e) => setQ(e.target.value)}
            className="w-24 rounded-lg border border-slate-300 px-2 py-1.5 text-sm shadow-sm" placeholder="units" />
        </label>
        <button onClick={add} className="rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700">Add</button>
        {demos.map((d) => (
          <button key={d.id} onClick={() => setCommitments(d.commitments.map((c) => ({ ...c, label: `DEMO (hypothetical): ${d.label}` })))}
            className="flex items-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-3 py-1.5 text-sm text-amber-900 hover:bg-amber-100"
            title={d.note}>
            <FlaskConical className="h-4 w-4" /> Load hypothetical demo
          </button>
        ))}
        {commitments.length > 0 && (
          <button onClick={() => setCommitments([])} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">Clear</button>
        )}
      </div>
      <div className="mt-3 flex flex-wrap gap-2 text-xs">
        {commitments.length === 0 && <span className="text-slate-500">No commitments applied: figures show forecast demand only.</span>}
        {commitments.map((c, i) => (
          <span key={i} className={`rounded-full px-3 py-1 ring-1 ${c.label?.startsWith('DEMO') ? 'bg-amber-50 text-amber-900 ring-amber-200' : 'bg-blue-50 text-blue-900 ring-blue-200'}`}>
            {c.label?.startsWith('DEMO') && <b>HYPOTHETICAL · </b>}{units(c.quantity)} × {c.product_id} @ {c.warehouse_id}
          </span>
        ))}
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Rankings
// ---------------------------------------------------------------------------

function AbsoluteRanking({ rows }) {
  return (
    <Card title="Largest projected shortfall"
      subtitle="Units short in the EXPECTED scenario over the next 7 days, summed across warehouses. Chronic gaps surface here.">
      {rows.length === 0 ? <p className="text-sm text-slate-500">No projected shortfall.</p> : (
        <table className="w-full text-sm">
          <thead className="text-xs text-slate-500"><tr className="text-left">
            <th className="pb-2 pr-2 font-medium">#</th><th className="pb-2 font-medium">Product</th>
            <th className="pb-2 text-right font-medium">Short (expected)</th>
            <th className="pb-2 pl-4 text-right font-medium">Short (best case)</th>
            <th className="pb-2 pl-4 font-medium">Locations short</th><th className="pb-2 font-medium">Worst</th>
          </tr></thead>
          <tbody className="divide-y divide-slate-100 tabular-nums">
            {rows.slice(0, 6).map((r, i) => (
              <tr key={r.product_id}>
                <td className="py-1.5 pr-2 text-slate-400">{i + 1}</td>
                <td className="py-1.5 font-medium text-slate-900">{r.product_id}</td>
                <td className="py-1.5 text-right">{units(r.shortfall)}</td>
                <td className="py-1.5 pl-4 text-right text-slate-500">{units(r.best_case_shortfall)}</td>
                <td className="py-1.5 pl-4 text-xs text-slate-600">{r.locations.join(', ')}</td>
                <td className="py-1.5"><Badge tone={RISK_TONE[r.worst_risk]}>{r.worst_risk}</Badge></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}

function EmergingRanking({ rows, series }) {
  return (
    <Card title="Most urgent emerging risk"
      subtitle="Triage score from CHANGE signals: surge, supplier delay notice, customer deadline, thin cover, stuck supply. A ranking aid, not a probability.">
      {rows.length === 0 ? <p className="text-sm text-slate-500">No emerging risks.</p> : (
        <ul className="divide-y divide-slate-100">
          {rows.slice(0, 5).map((r, i) => {
            const s = series.find((x) => x.product_id === r.product_id && x.warehouse_id === r.top_location)
            return (
              <li key={r.product_id} className="py-2">
                <div className="flex items-center gap-2 text-sm">
                  <span className="w-4 text-slate-400">{i + 1}</span>
                  <span className="font-medium text-slate-900">{r.product_id}</span>
                  <span className="text-xs text-slate-500">most exposed at {r.top_location} · {num(r.min_cover, 1)} days cover</span>
                  <span className="ml-auto rounded-md bg-slate-900 px-2 py-0.5 text-xs font-semibold text-white tabular-nums">{r.emerging_score}</span>
                </div>
                <div className="mt-1 flex flex-wrap gap-1 pl-6">
                  {(s?.emerging_drivers ?? []).map((d) => (
                    <span key={d.driver} className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-700">+{d.points} {d.driver}</span>
                  ))}
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Charts
// ---------------------------------------------------------------------------

/** Grouped bars: end-of-week stock per warehouse under each supply scenario. */
function ScenarioComparison({ rows }) {
  const data = rows.map((s) => ({
    warehouse: s.warehouse_id,
    confirmed: s.scenarios.confirmed.end_stock,
    expected: s.scenarios.expected.end_stock,
    best_case: s.scenarios.best_case.end_stock,
    safety: s.safety_stock,
  }))
  return (
    <div className="h-64">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} barGap={2}>
          <CartesianGrid stroke={COLORS.grid} vertical={false} />
          <XAxis dataKey="warehouse" {...axisProps} />
          <YAxis {...axisProps} width={48} />
          <Tooltip formatter={(v, n) => [units(v), SCENARIO_LABELS[n] ?? n]} contentStyle={{ fontSize: 12, borderRadius: 8 }} />
          <Legend iconSize={10} wrapperStyle={{ fontSize: 12 }} itemSorter={scenarioOrder} formatter={(v) => legendText(SCENARIO_LABELS[v])} />
          <ReferenceLine y={0} stroke={COLORS.axis} />
          {SCENARIOS.map((k) => (
            <Bar key={k} dataKey={k} fill={SCENARIO_COLORS[k]} radius={[4, 4, 0, 0]} maxBarSize={36} isAnimationActive={false} />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </div>
  )
}

/** Daily projected stock (3 scenarios) vs daily demand for ONE warehouse. */
function ProjectionChart({ s }) {
  const data = s.scenarios.expected.daily.map((d, i) => ({
    date: d.date,
    demand: d.demand + d.commitments,
    confirmed: s.scenarios.confirmed.daily[i].available,
    expected: d.available,
    best_case: s.scenarios.best_case.daily[i].available,
  }))
  data.unshift({ date: 'start', confirmed: s.on_hand, expected: s.on_hand, best_case: s.on_hand })
  return (
    <div className="h-64">
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart data={data} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
          <CartesianGrid stroke={COLORS.grid} vertical={false} />
          <XAxis dataKey="date" {...axisProps} tickFormatter={(d) => (d === 'start' ? 'Today' : shortDate(d))} />
          <YAxis {...axisProps} width={48} />
          <Tooltip labelFormatter={(d) => (d === 'start' ? 'Today (on hand)' : shortDate(d))}
            formatter={(v, n) => [units(v), n === 'demand' ? 'Demand + commitments' : SCENARIO_LABELS[n]]}
            contentStyle={{ fontSize: 12, borderRadius: 8 }} />
          <Legend iconSize={10} wrapperStyle={{ fontSize: 12 }} itemSorter={scenarioOrder}
            formatter={(v) => legendText(v === 'demand' ? 'Daily demand + commitments' : SCENARIO_LABELS[v])} />
          <Bar dataKey="demand" fill="#cbd5e1" radius={[4, 4, 0, 0]} maxBarSize={18} isAnimationActive={false} />
          <ReferenceLine y={0} stroke={COLORS.critical} strokeDasharray="4 3"
            label={{ value: 'Stockout', position: 'insideBottomRight', fontSize: 10, fill: COLORS.critical }} />
          <ReferenceLine y={s.safety_stock} stroke={COLORS.axis} strokeDasharray="4 3"
            label={{ value: `Safety stock ${s.safety_stock}`, position: 'insideTopLeft', fontSize: 10, fill: COLORS.inkSecondary }} />
          {SCENARIOS.map((k) => (
            <Line key={k} dataKey={k} stroke={SCENARIO_COLORS[k]} strokeWidth={2} dot={{ r: 2 }} isAnimationActive={false} />
          ))}
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Tables and explanation panels
// ---------------------------------------------------------------------------

function BreakdownTable({ rows, selected, onSelect }) {
  const cols = [
    ['On hand', (s) => units(s.on_hand)],
    ['Base 7d', (s) => units(s.demand.base_7d)],
    ['Planning 7d', (s) => units(s.demand.planning_7d)],
    ['Commit.', (s) => units(s.commitments_7d)],
    ['Expected in', (s) => units(s.receipts.expected_7d)],
    ['Uncertain in', (s) => units(s.receipts.uncertain_7d)],
    ['Safety stock', (s) => units(s.safety_stock)],
    ['Projected end', (s) => units(s.projected_available)],
    ['Shortfall', (s) => units(s.projected_shortfall)],
    ['Cover (days)', (s) => (s.days_of_cover === null ? '∞' : num(s.days_of_cover, 1))],
  ]
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-xs text-slate-500"><tr>
          <th className="pb-2 text-left font-medium">Warehouse</th>
          {cols.map(([h]) => <th key={h} className="pb-2 pl-3 text-right font-medium">{h}</th>)}
          <th className="pb-2 pl-3 text-left font-medium">Risk</th>
        </tr></thead>
        <tbody className="divide-y divide-slate-100 tabular-nums">
          {rows.map((s) => (
            <tr key={s.warehouse_id} onClick={() => onSelect(s.warehouse_id)}
              className={`cursor-pointer hover:bg-slate-50 ${selected === s.warehouse_id ? 'bg-blue-50/60' : ''}`}>
              <td className="py-2 font-medium text-slate-900">{s.warehouse_id}</td>
              {cols.map(([h, f]) => <td key={h} className={`py-2 pl-3 text-right ${h === 'Shortfall' && s.projected_shortfall > 0 ? 'font-semibold text-red-700' : ''}`}>{f(s)}</td>)}
              <td className="py-2 pl-3"><Badge tone={RISK_TONE[s.risk_level]}>{s.risk_level}</Badge></td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-slate-500">
        Projected end and shortfall use the EXPECTED scenario and {rows[0]?.demand.basis === 'base' ? 'base' : 'planning'} demand.
        Shortfall is the worst point in the week (negative stock = unmet demand). Click a row to inspect it.
      </p>
    </div>
  )
}

function WhyFlagged({ s }) {
  return (
    <div className="space-y-4 text-sm">
      <div>
        <div className="mb-1 flex items-center gap-2">
          <Badge tone={RISK_TONE[s.risk_level]}>{s.risk_level} risk</Badge>
          <span className="text-xs text-slate-500">{s.product_id} @ {s.warehouse_id}</span>
        </div>
        <ul className="space-y-1">
          {s.risk_reasons.map((r, i) => <li key={i} className="flex gap-2 text-slate-700"><AlertOctagon className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />{r}</li>)}
        </ul>
      </div>
      <div>
        <div className="mb-1 text-xs font-medium uppercase tracking-wide text-slate-500">
          Emerging-risk drivers · score {s.emerging_score}
          {s.emerging_score === 0 && s.emerging_drivers.length > 0 && ' (stock covers 21+ days, so these drivers are not scored here)'}
        </div>
        {s.emerging_drivers.length === 0 ? <p className="text-slate-500">No change signals.</p> : (
          <ul className="space-y-1.5">
            {s.emerging_drivers.map((d) => (
              <li key={d.driver} className="flex gap-2">
                <span className="mt-0.5 w-7 shrink-0 rounded bg-slate-100 text-center text-xs font-semibold text-slate-700">+{d.points}</span>
                <span className="text-slate-700"><b>{d.driver}.</b> {d.evidence} <span className="text-xs text-slate-500">[{d.sources.join(', ')}]</span></span>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="rounded-lg bg-slate-50 p-3 text-xs text-slate-600">
        <b>Safety stock {s.safety_stock}</b> = 1.65 × σ {num(s.safety_stock_sigma, 1)} (daily orders, last 28 days) × √5 (transfer days).
        {' '}Demand used: {units(s.demand.used_7d)} ({s.demand.basis}); 80% band upper {units(s.demand.used_7d_upper)}.
      </div>
    </div>
  )
}

function PurchaseOrders({ s }) {
  const pos = s.receipts.purchase_orders
  if (!pos.length) return <p className="text-sm text-slate-500">No pending purchase orders for this location.</p>
  return (
    <table className="w-full text-xs">
      <thead className="text-slate-500"><tr className="text-left">
        <th className="pb-2 pr-3 font-medium">PO</th><th className="pb-2 pr-3 font-medium">Supplier</th>
        <th className="pb-2 text-right font-medium">Units</th><th className="pb-2 pl-3 font-medium">Category</th>
        <th className="pb-2 pl-3 font-medium">Counted in</th><th className="pb-2 pl-3 font-medium">Why</th>
      </tr></thead>
      <tbody className="divide-y divide-slate-100 align-top">
        {pos.map((p) => (
          <tr key={p.po_id}>
            <td className="py-1.5 pr-3 font-medium">{p.po_id}</td>
            <td className="py-1.5 pr-3">{p.supplier_id}</td>
            <td className="py-1.5 text-right tabular-nums">{p.ordered_units}</td>
            <td className="py-1.5 pl-3"><Badge tone={CATEGORY_TONE[p.category]}>{CATEGORY_LABEL[p.category]}</Badge></td>
            <td className="py-1.5 pl-3 whitespace-nowrap">
              {p.in_expected ? `Expected (${p.expected_qty} u, ${shortDate(p.expected_arrival)})` : p.in_best_case ? `Best case only (${p.best_qty} u)` : 'Not counted'}
            </td>
            <td className="py-1.5 pl-3 text-slate-600">{p.reason}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function TransferCard({ t }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={TRANSFER_TONE[t.status]}>{t.status.replace('_', ' ')}</Badge>
        <span className="font-medium text-slate-900">{t.product_id}</span>
        {t.from_warehouse ? (
          <span className="flex items-center gap-1 text-sm text-slate-700">
            {t.from_warehouse} <ArrowRight className="h-3.5 w-3.5" /> {t.to_warehouse}
            <b className="ml-1 tabular-nums">{units(t.quantity)} units</b>
            <span className="text-xs text-slate-500">· arrives {t.arrival_date}</span>
          </span>
        ) : <span className="text-sm text-slate-700">→ {t.to_warehouse} needs {units(t.need)} units</span>}
      </div>
      <p className="mt-2 text-sm text-slate-700">{t.summary}</p>
      {t.checks.length > 0 && (
        <ul className="mt-3 grid gap-1.5 md:grid-cols-2">
          {t.checks.map((c) => (
            <li key={c.check} className="flex gap-2 text-xs text-slate-600">
              {c.passed ? <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" /> : <XCircle className="h-4 w-4 shrink-0 text-red-600" />}
              <span><b className="text-slate-800">{c.check}:</b> {c.detail}</span>
            </li>
          ))}
        </ul>
      )}
      {t.policy_notes.length > 0 && (
        <ul className="mt-3 space-y-1 border-t border-slate-100 pt-2">
          {t.policy_notes.map((n) => (
            <li key={n.doc} className="flex gap-2 text-xs text-slate-600"><FileText className="h-3.5 w-3.5 shrink-0 text-slate-400" /><span><b>{n.doc}:</b> {n.note}</span></li>
          ))}
        </ul>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function InventoryPage() {
  const products = useApi(() => api.products(), [])
  const warehouses = useApi(() => api.warehouses(), [])
  const demos = useApi(() => api.shortageDemoScenarios(), [])
  const [basis, setBasis] = useState('planning')
  const [commitments, setCommitments] = useState([])
  const [product, setProduct] = useState(urlParams.get('product') || 'P101')
  const [warehouse, setWarehouse] = useState(urlParams.get('warehouse') || 'WH-WEST')
  const [showAll, setShowAll] = useState(false)
  // JSON.stringify makes the dependency change only when the commitment list really changes.
  const result = useApi(() => api.shortages(basis, commitments), [basis, JSON.stringify(commitments)])
  const r = result.data

  const productRows = useMemo(() => (r ? r.series.filter((s) => s.product_id === product) : []), [r, product])
  const selected = productRows.find((s) => s.warehouse_id === warehouse) ?? productRows[0]
  const productTransfers = r ? r.transfers.filter((t) => t.product_id === product) : []
  const counts = r ? r.series.reduce((a, s) => ({ ...a, [s.risk_level]: (a[s.risk_level] || 0) + 1 }), {}) : {}

  return (
    <div className="space-y-5">
      {/* ---- Controls ---- */}
      <div className="flex flex-wrap items-center gap-4">
        <Select label="Demand basis" value={basis} onChange={setBasis} options={[
          { value: 'planning', label: 'Planning (stress case: surge persists)' },
          { value: 'base', label: 'Base forecast' },
        ]} />
        {r && <span className="text-xs text-slate-500">Horizon {r.horizon_start} → {r.horizon_end} · as of {r.as_of_date}</span>}
      </div>
      <CommitmentPanel products={products.data ?? []} warehouses={warehouses.data ?? []}
        commitments={commitments} setCommitments={setCommitments} demos={demos.data ?? []} horizonEnd={r?.horizon_end} />

      {result.error && <ErrorBox message={result.error} />}
      {result.loading && !r && <Loading label="Projecting stock…" />}

      {r && (
        <>
          {/* ---- KPI tiles ---- */}
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <Stat label="Critical locations" value={counts.critical || 0} caption="Short even in the best case" tone="critical" icon={AlertOctagon} />
            <Stat label="High-risk locations" value={counts.high || 0} caption="Short unless uncertain supply arrives" tone="warning" />
            <Stat label="Total expected shortfall" value={units(r.series.reduce((a, s) => a + s.projected_shortfall, 0))}
              caption="Units, all products, next 7 days" icon={Package} />
            <Stat label="Transfer options" value={r.transfers.filter((t) => t.status === 'recommended' || t.status === 'partial').length}
              caption={`${r.transfers.filter((t) => t.status === 'recommended').length} full, ${r.transfers.filter((t) => t.status === 'partial').length} partial · ${r.transfers.filter((t) => t.status === 'no_source').length} needs with no safe source`} icon={Truck} />
          </div>

          {/* ---- Two separate rankings ---- */}
          <div className="grid gap-5 xl:grid-cols-2">
            <AbsoluteRanking rows={r.rankings.absolute_products} />
            <EmergingRanking rows={r.rankings.emerging_products} series={r.series} />
          </div>

          {/* ---- Product drill-down ---- */}
          <div className="flex flex-wrap items-center gap-4 border-t border-slate-200 pt-5">
            <Select label="Product" value={product} onChange={setProduct}
              options={(products.data ?? []).map((p) => ({ value: p, label: p }))} />
            <Select label="Warehouse" value={selected?.warehouse_id ?? warehouse} onChange={setWarehouse}
              options={(warehouses.data ?? []).map((w) => ({ value: w, label: w }))} />
          </div>

          <div className="grid gap-5 xl:grid-cols-2">
            <Card title={`Three supply scenarios · ${product}`} subtitle="Projected stock at the end of the 7-day horizon. Below zero = unmet demand.">
              <ScenarioComparison rows={productRows} />
            </Card>
            {selected && (
              <Card title={`Projected stock vs demand · ${product} @ ${selected.warehouse_id}`}
                subtitle="Day-by-day projection under each scenario; grey bars are daily demand plus commitments.">
                <ProjectionChart s={selected} />
              </Card>
            )}
          </div>

          <Card title={`Warehouse breakdown · ${product}`}>
            <BreakdownTable rows={productRows} selected={selected?.warehouse_id} onSelect={setWarehouse} />
          </Card>

          {selected && (
            <div className="grid gap-5 xl:grid-cols-2">
              <Card title="Why this location is flagged"><WhyFlagged s={selected} /></Card>
              <Card title={`Pending purchase orders · ${selected.warehouse_id}`}
                subtitle="Each PO is counted in at most one place; delivered POs are already in on-hand stock.">
                <PurchaseOrders s={selected} />
              </Card>
            </div>
          )}

          {/* ---- Transfers ---- */}
          <Card title={`Transfer options · ${product}`}
            subtitle="5-day transit (DOC-001). Sources keep their stress demand, commitments and safety stock (DOC-007)."
            actions={<button onClick={() => setShowAll(!showAll)} className="text-xs text-blue-700 hover:underline">{showAll ? 'Show this product only' : 'Show all products'}</button>}>
            <div className="space-y-3">
              {(showAll ? r.transfers : productTransfers).length === 0 && (
                <p className="flex gap-2 text-sm text-slate-600"><Info className="mt-0.5 h-4 w-4 shrink-0" />
                  No warehouse of {product} needs stock this week under the current scenario, so no transfer is proposed.
                  {product === 'P101' && commitments.length === 0 && ' Add the priority-order quantity (or load the hypothetical demo) to test a transfer.'}</p>
              )}
              {(showAll ? r.transfers : productTransfers).map((t, i) => <TransferCard key={i} t={t} />)}
            </div>
          </Card>

          {/* ---- Assumptions ---- */}
          <Card title="Assumptions behind these numbers">
            <ul className="grid gap-1.5 text-sm text-slate-700 md:grid-cols-2">
              {r.assumptions.map((a, i) => <li key={i} className="flex gap-2"><Info className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />{a}</li>)}
            </ul>
            {r.data_warnings.length > 0 && <div className="mt-3"><ErrorBox message={r.data_warnings.join(' ')} /></div>}
          </Card>
        </>
      )}
    </div>
  )
}
