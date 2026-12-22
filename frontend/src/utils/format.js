/**
 * Number formatting helpers, so every page shows numbers the same way.
 */

/**
 * 1234.5 -> "1,235" (whole units). Halves round AWAY from zero (-118.5 -> -119),
 * matching the backend's whole() helper, so a number never differs by one
 * between a table and a sentence. (Math.round alone would give -118.)
 */
const roundHalfAway = (v) => Math.sign(v) * Math.round(Math.abs(v))
export const units = (v) => (v === null || v === undefined ? '—' : roundHalfAway(v).toLocaleString('en-IN'))

/** 0.1157 -> "11.6%". */
export const pct = (v, digits = 1) => (v === null || v === undefined ? '—' : `${(v * 100).toFixed(digits)}%`)

/** 0.706 -> "+70.6%" (signed change). */
export const signedPct = (v, digits = 0) =>
  v === null || v === undefined ? '—' : `${v >= 0 ? '+' : ''}${(v * 100).toFixed(digits)}%`

/** 4.99 -> "4.99". */
export const num = (v, digits = 2) => (v === null || v === undefined ? '—' : Number(v).toFixed(digits))
