/**
 * App shell: sidebar navigation + top bar + the active page.
 *
 * NAVIGATION DESIGN
 * A simple `page` state variable instead of a router library: the dashboard
 * has six fixed pages, so a router would add a dependency without adding
 * value. Every page receives `navigate(pageId)` so cards can link to detail
 * pages (e.g. a dashboard alert opens Inventory Intelligence).
 *
 * DEMO DEEP LINKS (read once from the URL):
 *   ?page=inventory&product=P103      open a page with a preselected product
 *   ?page=ask&auto=1                  ask the business question on load
 * An unknown ?page value falls back to the dashboard.
 *
 * The top bar calls GET /api/health once to show whether the backend is
 * reachable and which date the data runs up to ("as of").
 */
import { useRef, useState } from 'react'
import {
  Activity, BrainCircuit, Database, LayoutDashboard, Package, TrendingUp, Truck,
} from 'lucide-react'
import { api } from './services/api'
import { useApi } from './hooks/useApi'
import AskPage from './pages/AskPage'
import DashboardPage from './pages/DashboardPage'
import DataQuality from './pages/DataQuality'
import ForecastPage from './pages/ForecastPage'
import InventoryPage from './pages/InventoryPage'
import SupplierPage from './pages/SupplierPage'

// Sidebar entries, in the order of the demo story. `component` renders in the main area.
const PAGES = [
  { id: 'dashboard', label: 'Executive Dashboard', icon: LayoutDashboard, component: DashboardPage },
  { id: 'forecast', label: 'Demand Forecasting', icon: TrendingUp, component: ForecastPage },
  { id: 'inventory', label: 'Inventory Intelligence', icon: Package, component: InventoryPage },
  { id: 'suppliers', label: 'Supplier Intelligence', icon: Truck, component: SupplierPage },
  { id: 'ask', label: 'Operational Intelligence', icon: BrainCircuit, component: AskPage },
  { id: 'quality', label: 'Data Quality', icon: Database, component: DataQuality },
]

function initialPage() {
  const requested = new URLSearchParams(window.location.search).get('page')
  return PAGES.some((p) => p.id === requested) ? requested : 'dashboard'
}

export default function App() {
  const [page, setPage] = useState(initialPage)
  const mainRef = useRef(null)
  const health = useApi(() => api.health(), [])
  const active = PAGES.find((p) => p.id === page)
  const Page = active.component

  /** Switch page and scroll back to the top, so a linked page opens at its start. */
  const navigate = (id) => {
    setPage(id)
    mainRef.current?.scrollTo({ top: 0 })
  }

  return (
    <div className="flex h-full">
      {/* ---------- Sidebar ---------- */}
      <aside className="flex w-64 shrink-0 flex-col bg-slate-900 text-slate-300">
        <div className="flex items-center gap-2.5 px-5 py-5">
          <div className="grid h-8 w-8 place-items-center rounded-lg bg-blue-600 text-white"><Activity className="h-4 w-4" /></div>
          <div>
            <div className="text-sm font-semibold text-white">Supply Chain IQ</div>
            <div className="text-[11px] text-slate-400">Demand & Shortage Intelligence</div>
          </div>
        </div>
        <nav className="flex-1 space-y-0.5 px-3">
          {PAGES.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              onClick={() => navigate(id)}
              className={`flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm transition ${
                page === id ? 'bg-slate-800 text-white' : 'hover:bg-slate-800/60 hover:text-white'
              }`}
            >
              <Icon className="h-4 w-4" /> {label}
            </button>
          ))}
        </nav>
        <div className="px-5 py-4 text-[11px] leading-relaxed text-slate-500">
          HCLTech Hackathon prototype. Every figure is computed in Python from the supplied workbook;
          the optional LLM only explains them.
        </div>
      </aside>

      {/* ---------- Main area ---------- */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-between border-b border-slate-200 bg-white px-8 py-4">
          <h1 className="text-lg font-semibold text-slate-900">{active.label}</h1>
          <div className="flex items-center gap-2 text-xs">
            {health.loading && <span className="text-slate-400">Connecting…</span>}
            {health.error && <span className="rounded-full bg-red-100 px-3 py-1 text-red-700">Backend offline</span>}
            {health.data && (
              <span className="rounded-full bg-emerald-50 px-3 py-1 text-emerald-700 ring-1 ring-emerald-200">
                ● Live · data as of {health.data.as_of_date}
              </span>
            )}
          </div>
        </header>
        <main ref={mainRef} className="flex-1 overflow-y-auto px-8 py-6">
          <Page navigate={navigate} />
        </main>
      </div>
    </div>
  )
}
