import { useEffect, useState } from 'react'

/**
 * Who refused a read, and so which banner says it: the gateway, whose
 * session-expired banner asks for a sign-in (`sign-in`), or a proxy in front of
 * it, whose banner asks for a reload (`proxy`). The two share one element and
 * one latch in `api/client`, so being up is not enough to tell which is shown.
 */
export type AuthRefusal = 'sign-in' | 'proxy'

/** The owner check's read, as `useViewerIsNotOwner` answers it. */
interface OwnerCheckRead {
  /** Who refused the read, when it failed on a refusal (`AuthRefusal`). */
  refusal: AuthRefusal | null
  /** A read of the check is in flight. */
  fetching: boolean
  /** Read the check again (react-query's `refetch`, stable across renders). */
  retry: (options?: { cancelRefetch?: boolean }) => Promise<unknown>
}

/**
 * The auth banner on screen and the refusal it says, or null with none up.
 * Read off the element, as `KiroPrerequisiteGate` does, so a suite that mocks
 * `api/client` wholesale is read the same way. The client puts the element in
 * place before the refused read rejects, so a render of that failure sees it.
 */
export function shownAuthBanner(): AuthRefusal | null {
  if (typeof document === 'undefined') return null
  const el = document.getElementById('mc-session-expired')
  if (!el) return null
  return el.dataset.variant === 'edge-challenge' ? 'proxy' : 'sign-in'
}

/**
 * Whether the auth banner already says why the first-run owner check failed,
 * so first run's on-hold notice stays away; and the re-read that follows a
 * sign-in.
 *
 * One refusal lasts until the check settles without one. A read again in
 * flight does not end it: react-query clears a failed read's error while it
 * refetches, and the refusal is still there when that read is refused too.
 *
 * A banner covers a refusal of its own kind once it has been up during it, and
 * keeps covering it after the reader closes it with its X, since the session is
 * as broken as it was. Every other failure keeps the notice and its Try again,
 * since nothing else says it:
 * - a refusal no banner covered (its renewal failed for a cause that raises
 *   none, such as a 429 or a gateway restart);
 * - a check that failed for another cause (a proxy's 502, say) while a banner
 *   is up for some other read;
 * - a gateway sign-in refusal while the proxy's reload banner is up: that
 *   banner names neither the cause nor a way to sign in.
 *
 * During a refusal the check is read again when the sign-in works:
 * - A sign-in or token through the banner (`mc-auth-recovered`) reads it
 *   afresh. A read still in flight was sent under the old sign-in.
 * - A rotation of the session, reactive or scheduled (`mc-auth-renewed`, from
 *   `refreshOnce`), wakes it once per refusal, and joins a read in flight,
 *   which already waits for that renewal (`readAfterRenewal`). A woken read
 *   the gateway refuses again starts a renewal of its own, so a gateway that
 *   keeps refusing after accepted renewals would otherwise keep the two going
 *   for as long as the page is open.
 */
export function useOwnerCheckSignIn(check: OwnerCheckRead, banner: AuthRefusal | null): boolean {
  const { refusal, fetching, retry } = check
  const [held, setHeld] = useState<{ kind: AuthRefusal | null; covered: boolean }>({ kind: null, covered: false })
  const kind = refusal ?? (fetching ? held.kind : null)
  const covered = kind !== null && ((held.kind === kind && held.covered) || banner === kind)
  if (kind !== held.kind || covered !== held.covered) setHeld({ kind, covered })
  const refused = kind !== null
  useEffect(() => {
    if (!refused) return
    let renewalSpent = false
    const onRecovered = () => { void retry() }
    const onRenewed = () => {
      if (renewalSpent) return
      renewalSpent = true
      void retry({ cancelRefetch: false })
    }
    window.addEventListener('mc-auth-recovered', onRecovered)
    window.addEventListener('mc-auth-renewed', onRenewed)
    return () => {
      window.removeEventListener('mc-auth-recovered', onRecovered)
      window.removeEventListener('mc-auth-renewed', onRenewed)
    }
  }, [refused, retry])
  return covered
}
