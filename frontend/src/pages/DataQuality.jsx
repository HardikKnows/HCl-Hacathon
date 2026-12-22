/**
 * Data Quality page.
 *
 * Shows every issue the backend loader found in the workbook (GET
 * /api/data/quality): what was wrong, how many rows, and what the system did
 * about it. This is our evidence for the brief's requirement to work "even
 * when some records are incomplete or inconsistent".
 */
import { useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import { api } from '../services/api'
import { useApi } from '../hooks/useApi'
import { Badge, Card, ErrorBox, Loading } from '../components/ui'

export default function DataQuality() {
  const { data, loading, error } = useApi(() => api.dataQuality(), [])
  // Which issue rows are expanded to show example records.
  const [open, setOpen] = useState({})

  if (loading) return <Loading label="Checking data quality…" />
  if (error) return <ErrorBox message={error} />

  return (
    <Card
      title="Data quality findings"
      subtitle="Detected automatically when the workbook is loaded. Nothing is silently corrected (DOC-014)."
    >
      <div className="divide-y divide-slate-100">
        {data.issues.map((issue) => {
          const key = `${issue.sheet}-${issue.check}`
          const isOpen = !!open[key]
          return (
            <div key={key} className="py-3">
              <button
                className="flex w-full items-start gap-3 text-left"
                onClick={() => setOpen({ ...open, [key]: !isOpen })}
              >
                {isOpen ? <ChevronDown className="mt-0.5 h-4 w-4 text-slate-400" /> : <ChevronRight className="mt-0.5 h-4 w-4 text-slate-400" />}
                <div className="flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={issue.severity}>{issue.severity}</Badge>
                    <span className="text-xs text-slate-500">{issue.sheet}</span>
                    <span className="text-sm font-medium text-slate-900">{issue.detail}</span>
                  </div>
                  <p className="mt-1 text-xs text-slate-600"><span className="font-medium">Action taken:</span> {issue.action}</p>
                </div>
                <span className="text-sm font-semibold tabular-nums text-slate-700">{issue.count}</span>
              </button>
              {isOpen && issue.examples.length > 0 && (
                <div className="mt-3 ml-7 overflow-x-auto rounded-lg border border-slate-200">
                  <table className="min-w-full text-xs">
                    <thead className="bg-slate-50 text-slate-500">
                      <tr>{Object.keys(issue.examples[0]).map((c) => <th key={c} className="px-3 py-2 text-left font-medium">{c}</th>)}</tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {issue.examples.map((row, i) => (
                        <tr key={i}>{Object.values(row).map((v, j) => <td key={j} className="px-3 py-1.5 tabular-nums">{v === null ? '—' : String(v)}</td>)}</tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )
        })}
      </div>
    </Card>
  )
}
