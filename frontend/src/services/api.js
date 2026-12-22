/**
 * API client: every HTTP call the frontend makes goes through this file.
 *
 * WHY ONE FILE
 * Components never build URLs themselves. If an endpoint changes, we fix it
 * here once. It also gives judges a single list of the frontend <-> backend
 * contract.
 *
 * baseURL is "/api" (a relative path). In development, Vite proxies /api to
 * the FastAPI server on port 8000 (see vite.config.js).
 */
import axios from 'axios'

const client = axios.create({
  baseURL: '/api',
  timeout: 30000, // 30 s: the first forecast call trains models and can take a few seconds.
})

/**
 * Convert any Axios error into a readable message for the UI.
 * The backend returns {detail: "..."} for validation and 400 errors.
 */
export function errorMessage(err) {
  if (err?.response?.data?.detail) {
    const d = err.response.data.detail
    return typeof d === 'string' ? d : JSON.stringify(d)
  }
  if (err?.code === 'ERR_NETWORK') return 'Cannot reach the backend. Is uvicorn running on port 8000?'
  return err?.message || 'Unknown error'
}

// Each function returns the response body (`.data`) so callers get plain JSON.
export const api = {
  health: () => client.get('/health').then((r) => r.data),
  dashboard: () => client.get('/dashboard/summary').then((r) => r.data),
  products: () => client.get('/products').then((r) => r.data.items),
  warehouses: () => client.get('/warehouses').then((r) => r.data.items),
  dataQuality: () => client.get('/data/quality').then((r) => r.data),

  // --- Engine 1: demand forecasting ---
  // warehouse = 'ALL' returns the product total across all warehouses.
  forecast: (product, warehouse = 'ALL') =>
    client.get('/demand/forecast', { params: { product_id: product, warehouse_id: warehouse } }).then((r) => r.data),
  forecastEvaluation: () => client.get('/demand/evaluation').then((r) => r.data),
  demandOverview: () => client.get('/demand/overview').then((r) => r.data),

  // --- Engine 2: inventory shortage ---
  // With no commitments we call the cached GET; with planner commitments we POST a simulation.
  shortages: (demandBasis = 'planning', commitments = []) =>
    commitments.length
      ? client.post('/shortages/simulate', { demand_basis: demandBasis, commitments }).then((r) => r.data)
      : client.get('/shortages', { params: { demand_basis: demandBasis } }).then((r) => r.data),
  shortageDemoScenarios: () => client.get('/shortages/demo-scenarios').then((r) => r.data.scenarios),

  // --- Engine 3: supplier intelligence ---
  supplierRisk: () => client.get('/suppliers/risk').then((r) => r.data),
  // quantity is optional: when given, the backend calculates total and premium cost.
  supplierComparison: (product, quantity) =>
    client.get('/suppliers/comparison', { params: { product_id: product, ...(quantity ? { quantity } : {}) } }).then((r) => r.data),

  // --- Engine 4: operational intelligence (planner Q&A) ---
  // The OpenAI key lives only on the server; the browser sees status and answers, never the key.
  llmStatus: () => client.get('/intelligence/status').then((r) => r.data),
  ask: (question, { useLlm = true, commitments = [] } = {}) =>
    client.post('/intelligence/ask', { question, use_llm: useLlm, commitments }, { timeout: 90000 }).then((r) => r.data),
}
