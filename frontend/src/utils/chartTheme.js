/**
 * Chart colours and shared Recharts styling.
 *
 * Colours follow a validated categorical palette (colour-blind-safe for the
 * first slots, in this fixed order). Rules we follow:
 *  - A colour always means the same thing on every page (blue = demand/orders,
 *    orange = scenario/planning), never "whatever series came first".
 *  - Status colours (critical/warning/good) are reserved for states such as
 *    "stockout" or "high risk" and always appear with a text label.
 *  - Gridlines and axes are light grey so the data stands out.
 */
export const COLORS = {
  series1: '#257de0', // blue:   ACTUAL customer orders (what really happened)
  series2: '#f47230', // orange: MODEL forecast (future, and back-tested past)
  series3: '#00b894', // aqua:   SCENARIO (surge-persists planning demand)
  band: '#f47230',    // forecast uncertainty band = forecast colour at low opacity
  critical: '#dc3c3d',
  serious: '#f18a59',
  warning: '#fbb315',
  good: '#0aac23',
  grid: '#e7e7e7',
  axis: '#c2c2c2',
  inkSecondary: '#666666',
}

/**
 * Supply scenarios are NESTED and ORDERED (confirmed is inside expected, which
 * is inside best case), so they use one blue ramp from dark to light rather than
 * unrelated colours: darker = more certain.
 */
export const SCENARIO_COLORS = {
  confirmed: '#1757ac',
  expected: '#338ced',
  best_case: '#84b9f3',
}
export const SCENARIO_LABELS = {
  confirmed: 'Confirmed (on hand only)',
  expected: 'Expected (+ reliable open POs)',
  best_case: 'Best case (+ uncertain POs)',
}

/** Badge tone for each risk level (status colours always come with a text label). */
export const RISK_TONE = { critical: 'critical', high: 'high', medium: 'warning', low: 'ok' }

/** Props shared by every X/Y axis so all charts look the same. */
export const axisProps = {
  stroke: COLORS.axis,
  tick: { fill: COLORS.inkSecondary, fontSize: 11 },
  tickLine: false,
}

/** Short date label for axes: "2026-09-28" -> "28 Sep". */
export function shortDate(iso) {
  const d = new Date(`${iso}T00:00:00`)
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })
}
