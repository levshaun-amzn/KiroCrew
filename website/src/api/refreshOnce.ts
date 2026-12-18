/**
 * Process-wide single-flight POST /api/auth/refresh.
 *
 * Both recovery paths call this:
 *  - the proactive scheduler + on-boot /api/auth/me recovery (useRefreshScheduler)
 *  - the reactive warm-path background-poll recovery (api/client checkSessionExpired)
 *
 * Funnelling through ONE single-flight means at most one refresh is ever in
 * flight regardless of which path detects the access-cookie lapse. Without it,
 * a cold reopen could fire the hook's /api/auth/me-403 refresh and the first
 * background-poll-403 refresh near-simultaneously — two POSTs presenting the
 * same pre-rotation refresh cookie. (The server tolerates that via its
 * multi-tab grace window, but de-duping removes the redundant POST entirely.)
 *
 * The outcome is logged here once per actual refresh (status only, never the
 * token/cookie) so BOTH paths emit a console breadcrumb — a recurrence is
 * visible in the browser console, not only from server-side rotation counts.
 */

import { registerModuleStateReset, settleInThisTest } from '../lib/moduleStateReset'

export interface RefreshResult {
  ok: boolean
  status: number
  body: unknown
}

let _inFlight: Promise<RefreshResult> | null = null
// Rotations so far in this page. Only ever counts up, so no test reset clears it:
// a reader compares two of its own readings and never the value itself.
let _rotations = 0

/**
 * How long one exchange may take, its answer's body included. A proxy that holds
 * the POST open, or a body that never ends, would otherwise leave every read that
 * waits on this renewal (`readAfterRenewal`) pending with no message and no retry.
 * Well above a slow gateway's answer. It ends as a transient failure, as a network
 * error does, so the next trigger tries again.
 */
export const REFRESH_DEADLINE_MS = 20_000

/**
 * How many refreshes have rotated the session in this page so far. A read notes
 * it as it goes out; when the gateway refuses it, a higher count says a renewal
 * answered since, and an unchanged one that none did (`checkSessionExpired` starts
 * none while the banner is up), so the same sign-in would only be refused again.
 */
export function sessionRotations(): number {
  return _rotations
}

/**
 * `mc-auth-renewed`: a refresh rotated the session. Sent here, once per
 * rotation, so both callers above say it: a read that failed on the lapse and
 * that nothing reads again on its own can listen for it. No banner was up for
 * a silent or scheduled rotation, so `removeAuthBanner` sends no
 * `mc-auth-recovered` for it.
 */
function announceRenewal(): void {
  if (typeof window === 'undefined') return
  try { window.dispatchEvent(new CustomEvent('mc-auth-renewed')) } catch { /* ignore */ }
}

export function refreshOnce(): Promise<RefreshResult> {
  if (_inFlight) return _inFlight
  _inFlight = (async (): Promise<RefreshResult> => {
    let status = 0
    let ok = false
    let body: unknown = null
    let timedOut = false
    const abort = new AbortController()
    let expire: () => void = () => {}
    const expired = new Promise<never>((_, reject) => { expire = () => reject(new Error('refresh deadline')) })
    expired.catch(() => { /* raced below; this only keeps a late expiry from going unhandled */ })
    const deadline = setTimeout(() => {
      timedOut = true
      expire()
      abort.abort()
    }, REFRESH_DEADLINE_MS)
    // Fenced: an answer a test reset made stale never arrives, so it logs and settles
    // nothing; the deadline is raced inside the fence, so a stale expiry does not either.
    const bounded = <T>(work: Promise<T>): Promise<T> => settleInThisTest(Promise.race([work, expired]))
    try {
      const resp = await bounded(fetch('/api/auth/refresh', { method: 'POST', credentials: 'include', signal: abort.signal }))
      status = resp.status
      ok = resp.ok
      // A body that does not end in time is read as none: the status already says
      // whether the session rotated.
      try { body = await bounded(resp.json()) } catch { /* no / invalid JSON body, or not in time */ }
      if (ok) {
        _rotations++
        // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
        console.info('[refresh] /api/auth/refresh -> 200 (session rotated)')
        announceRenewal()
      } else if (status === 401) {
        // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
        console.warn('[refresh] /api/auth/refresh -> 401 (terminal: chain revoked / no refresh cookie)')
      } else {
        // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
        console.warn(`[refresh] /api/auth/refresh -> ${status} (transient; will retry on next trigger)`)
      }
    } catch {
      // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
      console.warn(timedOut
        ? `[refresh] /api/auth/refresh no answer in ${REFRESH_DEADLINE_MS} ms (transient; will retry)`
        : '[refresh] /api/auth/refresh network error (transient; will retry)')
    } finally {
      clearTimeout(deadline)
    }
    return { ok, status, body }
  })()
  // Clear the single-flight slot once settled so the next lapse starts fresh.
  void _inFlight.finally(() => { _inFlight = null })
  return _inFlight
}

/**
 * The refresh in flight right now, or null when none is running.
 *
 * `checkSessionExpired` (api/client) starts a refresh on a 403 and hands the
 * ORIGINAL response back unchanged, so the request that tripped it still
 * rejects. Polls come around again on their own; a one-shot boot request (the
 * installed-theme catalog) has nothing to come around, so it awaits this and
 * replays once `ok` is true. Null means recovery has already settled or was
 * never attempted (the banner is up, or the embedded hub hand-off reloads the
 * whole document); `sessionRotations` tells the two apart.
 */
export function pendingRefresh(): Promise<RefreshResult> | null {
  return _inFlight
}

/** Test-only: clear the single-flight slot between cases. */
export function __resetRefreshOnceForTests(): void {
  _inFlight = null
}
registerModuleStateReset(__resetRefreshOnceForTests)
