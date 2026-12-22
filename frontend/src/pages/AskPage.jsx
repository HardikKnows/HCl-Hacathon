/**
 * Operational Intelligence page (Engine 4: planner Q&A).
 *
 * DATA FLOW
 *   GET  /api/intelligence/status   -> is the OpenAI narrator configured? (no key ever reaches the browser)
 *   POST /api/intelligence/ask      -> { answer (sectioned), narrator, evidence, documents }
 *
 * HOW TO READ AN ANSWER
 *   Headline        the direct answer
 *   Sections        communications / facts / estimates / assumptions /
 *                   recommendations / gaps, so estimates never look like facts
 *   Source chips    E# = evidence item computed by the Python engines,
 *                   DOC-### = document. Hover a chip to see its evidence.
 *   Narrator panel  which narrator wrote the text; if the LLM was used, its
 *                   reply passed the grounding validator; if it failed, why.
 */
import { useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle, BookOpen, Bot, Calculator, CheckCircle2, ChevronDown, ChevronRight, Cpu, FileText,
  FlaskConical, HelpCircle, Lightbulb, Loader2, MessageSquare, Send, ShieldCheck,
} from 'lucide-react'
import { api, errorMessage } from '../services/api'
import { useApi } from '../hooks/useApi'
import { Badge, Card, ErrorBox } from '../components/ui'

const SUGGESTED = [
  'Which product is most at risk next week, what do the latest supplier communications tell us, and what practical options should we consider before the customer deadline?',
  'Can S206 deliver P101 before the customer deadline, and at what cost?',
  'What is the status of P108 and why is it short?',
  'Is S201 reliable?',
  'What is our emergency transfer policy?',
]

const SECTIONS = [
  { key: 'communications', label: 'Latest supplier communications', icon: MessageSquare, tone: 'border-sky-200 bg-sky-50/40' },
  { key: 'facts', label: 'Facts (recorded data & current documents)', icon: BookOpen, tone: 'border-slate-200' },
  { key: 'estimates', label: 'Estimates (model outputs & projections)', icon: Calculator, tone: 'border-blue-200 bg-blue-50/30' },
  { key: 'recommendations', label: 'Recommended options', icon: Lightbulb, tone: 'border-emerald-200 bg-emerald-50/30' },
  { key: 'assumptions', label: 'Assumptions & planner inputs', icon: HelpCircle, tone: 'border-amber-200 bg-amber-50/30' },
  { key: 'gaps', label: 'Gaps, contradictions & superseded documents', icon: AlertTriangle, tone: 'border-orange-200 bg-orange-50/30' },
]
const KIND_STYLE = {
  fact: 'bg-slate-100 text-slate-700', estimate: 'bg-sky-100 text-sky-800', assumption: 'bg-amber-100 text-amber-900',
  recommendation: 'bg-emerald-100 text-emerald-800', gap: 'bg-orange-100 text-orange-800',
  superseded: 'bg-slate-200 text-slate-500 line-through', document: 'bg-indigo-100 text-indigo-800',
}

/** Source chip: E# shows its evidence text on hover; DOC-### shows the document. */
function SourceChip({ id, evidence, docs }) {
  const ev = evidence[id]
  const doc = docs[id]
  const title = ev ? `${ev.kind.toUpperCase()}: ${ev.text}` : doc ? `${doc.doc_id} (${doc.status}): ${doc.text}` : id
  const style = ev ? KIND_STYLE[ev.kind] : doc ? (doc.status === 'Current' ? KIND_STYLE.document : KIND_STYLE.superseded) : 'bg-slate-50 text-slate-500'
  return <span title={title} className={`cursor-help rounded px-1.5 py-0.5 text-[10px] font-semibold ${style}`}>{id}</span>
}

function NarratorPanel({ n }) {
  const [open, setOpen] = useState(false)
  const usedLlm = n.used === 'openai'
  return (
    <div className={`rounded-lg border px-4 py-3 text-sm ${usedLlm ? 'border-emerald-200 bg-emerald-50' : 'border-slate-200 bg-slate-50'}`}>
      <div className="flex flex-wrap items-center gap-2">
        {usedLlm ? <Bot className="h-4 w-4 text-emerald-700" /> : <Cpu className="h-4 w-4 text-slate-600" />}
        <b>{usedLlm ? `Written by OpenAI (${n.model})` : 'Written by the deterministic Python narrator'}</b>
        {usedLlm && <span className="flex items-center gap-1 text-xs text-emerald-800"><ShieldCheck className="h-3.5 w-3.5" />passed grounding validation</span>}
        {n.latency_ms != null && <span className="text-xs text-slate-500">· {n.latency_ms} ms</span>}
        <span className="text-xs text-slate-500">· status: {n.status}</span>
      </div>
      {n.detail && <p className="mt-1 text-xs text-slate-600">{n.detail}</p>}
      {n.validation_errors?.length > 0 && (
        <div className="mt-1">
          <button onClick={() => setOpen(!open)} className="flex items-center gap-1 text-xs text-amber-800">
            {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
            LLM reply rejected: {n.validation_errors.length} grounding problem(s)
          </button>
          {open && <ul className="ml-4 list-disc text-xs text-amber-900">{n.validation_errors.map((e, i) => <li key={i}>{e}</li>)}</ul>}
        </div>
      )}
    </div>
  )
}

export default function AskPage() {
  const status = useApi(() => api.llmStatus(), [])
  const demos = useApi(() => api.shortageDemoScenarios(), [])
  const [question, setQuestion] = useState(SUGGESTED[0])
  const [useLlm, setUseLlm] = useState(true)
  const [withDemo, setWithDemo] = useState(false)
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [showEvidence, setShowEvidence] = useState(false)

  const llmOn = status.data?.enabled
  // Demo deep link: ?page=ask&auto=1 asks the business question as soon as the narrator status is known.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get('auto') && status.data && !result && !loading) submit()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status.data])
  const submit = async (q = question) => {
    setLoading(true); setError(null)
    try {
      const commitments = withDemo && demos.data?.[0] ? demos.data[0].commitments.map((c) => ({ ...c, label: 'DEMO (hypothetical)' })) : []
      setResult(await api.ask(q, { useLlm: useLlm && llmOn, commitments }))
    } catch (e) { setError(errorMessage(e)) } finally { setLoading(false) }
  }

  // Look-up tables so source chips can show their evidence on hover.
  const evidence = useMemo(() => Object.fromEntries((result?.evidence ?? []).map((e) => [e.id, e])), [result])
  const docs = useMemo(() => Object.fromEntries([...(result?.documents.current ?? []), ...(result?.documents.superseded ?? [])].map((d) => [d.doc_id, d])), [result])

  return (
    <div className="space-y-5">
      {/* ---- Question ---- */}
      <Card title="Ask a planning question"
        subtitle="Numbers come from the Python engines; documents are retrieved and labelled current or superseded. The narrator only explains them."
        actions={status.data && (
          <span className={`flex items-center gap-1.5 rounded-full px-3 py-1 text-xs ring-1 ${llmOn ? 'bg-emerald-50 text-emerald-800 ring-emerald-200' : 'bg-slate-50 text-slate-600 ring-slate-200'}`}
            title={status.data.reason_disabled || ''}>
            {llmOn ? <Bot className="h-3.5 w-3.5" /> : <Cpu className="h-3.5 w-3.5" />}
            {llmOn ? `OpenAI narrator: ${status.data.model}` : 'Deterministic narrator (LLM not configured)'}
          </span>
        )}>
        <textarea value={question} onChange={(e) => setQuestion(e.target.value)} rows={3}
          className="w-full rounded-lg border border-slate-300 p-3 text-sm shadow-sm focus:border-blue-500 focus:outline-none" />
        <div className="mt-2 flex flex-wrap gap-2">
          {SUGGESTED.map((q) => (
            <button key={q} onClick={() => { setQuestion(q); submit(q) }}
              className="rounded-full bg-slate-100 px-3 py-1 text-xs text-slate-700 hover:bg-slate-200">{q.length > 70 ? `${q.slice(0, 67)}…` : q}</button>
          ))}
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-4 text-sm">
          <button onClick={() => submit()} disabled={loading}
            className="flex items-center gap-2 rounded-lg bg-blue-600 px-4 py-2 font-medium text-white hover:bg-blue-700 disabled:opacity-60">
            {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />} Ask
          </button>
          <label className={`flex items-center gap-2 ${llmOn ? 'text-slate-700' : 'text-slate-400'}`}>
            <input type="checkbox" checked={useLlm && !!llmOn} disabled={!llmOn} onChange={(e) => setUseLlm(e.target.checked)} />
            Use OpenAI narrator {!llmOn && '(add OPENAI_API_KEY and OPENAI_MODEL to backend/.env)'}
          </label>
          <label className="flex items-center gap-2 text-amber-900">
            <input type="checkbox" checked={withDemo} onChange={(e) => setWithDemo(e.target.checked)} />
            <FlaskConical className="h-4 w-4" /> Include hypothetical demo commitment (150 × P101 @ WH-WEST)
          </label>
        </div>
      </Card>

      {error && <ErrorBox message={error} />}

      {result && (
        <>
          {/* ---- Headline ---- */}
          <Card>
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
              <Badge tone="info">intent: {result.intent}</Badge>
              {result.focus.products.length > 0 && <span>focus: {result.focus.products.join(', ')}</span>}
              {result.focus.suppliers.length > 0 && <span>· suppliers: {result.focus.suppliers.join(', ')}</span>}
              <span>· data as of {result.as_of_date}</span>
              {result.commitments.length > 0 && <Badge tone="warning">includes hypothetical commitment</Badge>}
            </div>
            <p className={`mt-3 text-base leading-relaxed ${result.answer.insufficient_evidence ? 'text-amber-900' : 'text-slate-900'}`}>
              {result.answer.insufficient_evidence && <AlertTriangle className="mr-1 inline h-4 w-4" />}
              {result.answer.headline}
            </p>
            <div className="mt-4"><NarratorPanel n={result.narrator} /></div>
          </Card>

          {/* ---- Sections ---- */}
          <div className="grid gap-4 xl:grid-cols-2">
            {SECTIONS.filter((s) => result.answer[s.key]?.length).map(({ key, label, icon: Icon, tone }) => (
              <section key={key} className={`rounded-xl border bg-white p-4 ${tone}`}>
                <h3 className="mb-2 flex items-center gap-2 text-sm font-semibold text-slate-900"><Icon className="h-4 w-4" />{label}</h3>
                <ul className="space-y-2">
                  {result.answer[key].map((item, i) => (
                    <li key={i} className="text-sm text-slate-700">
                      {item.requires_approval && <Badge tone="high">needs approval</Badge>}{' '}
                      {item.text}
                      <span className="ml-1 inline-flex flex-wrap gap-1 align-middle">
                        {item.sources.filter((s) => /^(E\d+|DOC-\d{3})$/.test(s)).map((s) => <SourceChip key={s} id={s} evidence={evidence} docs={docs} />)}
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            ))}
          </div>

          {/* ---- Retrieved documents ---- */}
          <Card title="Retrieved documents" subtitle="TF-IDF passage retrieval with product/supplier/warehouse boosts. Superseded documents are shown as history only.">
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <div className="mb-2 flex items-center gap-1 text-xs font-medium uppercase tracking-wide text-emerald-700"><CheckCircle2 className="h-3.5 w-3.5" />Current</div>
                <ul className="space-y-2 text-xs">
                  {result.documents.current.map((d) => (
                    <li key={d.doc_id} className="flex gap-2"><FileText className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <span><b>{d.doc_id}</b> {d.title} <span className="text-slate-400">({d.type}, {d.effective_date}{d.score < 1 ? `, score ${d.score}` : ''})</span><br />
                        <span className="text-slate-600">“{d.best_passage.text}”</span></span></li>
                  ))}
                </ul>
              </div>
              <div>
                <div className="mb-2 flex items-center gap-1 text-xs font-medium uppercase tracking-wide text-slate-500"><AlertTriangle className="h-3.5 w-3.5" />Superseded (not current)</div>
                {result.documents.superseded.length === 0 ? <p className="text-xs text-slate-500">None matched.</p> : (
                  <ul className="space-y-2 text-xs">
                    {result.documents.superseded.map((d) => (
                      <li key={d.doc_id} className="text-slate-500"><b className="line-through">{d.doc_id}</b> {d.title} ({d.effective_date}) → replaced by <b>{(d.superseded_by || []).join(', ') || 'unknown'}</b><br />
                        <span className="line-through decoration-slate-300">“{d.text}”</span></li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          </Card>

          {/* ---- Evidence pack ---- */}
          <Card title={`Evidence pack (${result.evidence.length} items)`}
            subtitle="Everything the narrator was allowed to use. Numbers were computed by the Python engines before the narrator saw them."
            actions={<button onClick={() => setShowEvidence(!showEvidence)} className="text-xs text-blue-700 hover:underline">{showEvidence ? 'Hide' : 'Show'}</button>}>
            {showEvidence ? (
              <table className="w-full text-xs">
                <tbody className="divide-y divide-slate-100 align-top">
                  {result.evidence.map((e) => (
                    <tr key={e.id}>
                      <td className="py-1.5 pr-2 font-semibold text-slate-500">{e.id}</td>
                      <td className="py-1.5 pr-2"><span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${KIND_STYLE[e.kind]}`}>{e.kind}</span></td>
                      <td className="py-1.5 pr-2 text-slate-700">{e.text}</td>
                      <td className="py-1.5 text-slate-400">{e.sources.join(', ')}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : <p className="text-xs text-slate-500">Hidden. Hover any source chip above to see a single item.</p>}
          </Card>
        </>
      )}
    </div>
  )
}
