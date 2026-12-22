/**
 * useApi: a small reusable hook for "call the backend and show the result".
 *
 * Every page needs the same three states: loading, error, data. Writing that
 * logic once here keeps the page components short and consistent.
 *
 * Usage:
 *   const { data, loading, error, reload } = useApi(() => api.health(), [])
 *
 * @param {() => Promise<any>} fetcher  Function that performs the API call.
 * @param {any[]} deps                  Re-run the call when any of these change
 *                                      (e.g. the selected product).
 */
import { useCallback, useEffect, useState } from 'react'
import { errorMessage } from '../services/api'

export function useApi(fetcher, deps = []) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  // useCallback keeps the same function identity between renders unless the
  // dependencies change, so the effect below does not loop forever.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const run = useCallback(fetcher, deps)

  const load = useCallback(() => {
    let cancelled = false // Ignore a slow response if the user changed selection meanwhile.
    setLoading(true)
    setError(null)
    run()
      .then((result) => { if (!cancelled) setData(result) })
      .catch((err) => { if (!cancelled) setError(errorMessage(err)) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [run])

  useEffect(() => load(), [load])

  return { data, loading, error, reload: load }
}
