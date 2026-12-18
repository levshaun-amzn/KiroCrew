import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from './apiError'
import { pendingRefresh, sessionRotations, type RefreshResult } from './refreshOnce'
import { readAfterRenewal } from './readAfterRenewal'

vi.mock('./refreshOnce', async importOriginal => ({
  ...(await importOriginal<typeof import('./refreshOnce')>()),
  pendingRefresh: vi.fn(),
  sessionRotations: vi.fn(),
}))

const renewal = vi.mocked(pendingRefresh)
const rotations = vi.mocked(sessionRotations)

// What the gateway answers once the dashboard sign-in has run out.
const signInRefused = () => new ApiError(403, 'Token required', '', true)
const renewed = (ok: boolean): RefreshResult => ({ ok, status: ok ? 200 : 401, body: null })

// Waiting for a renewal still running, through the real client, is covered where
// the reads use it: App.shell.mobileConnect.test.tsx, milestones.test.tsx and
// App.firstRunSignedOut.test.tsx.
describe('readAfterRenewal', () => {
  let rotated = 0
  beforeEach(() => {
    rotated = 0
    renewal.mockReset().mockReturnValue(null)
    rotations.mockReset().mockImplementation(() => rotated)
  })

  it('reads once more at once when a renewal has already rotated the session', async () => {
    const read = vi.fn<() => Promise<string>>()
      .mockImplementationOnce(() => { rotated++; return Promise.reject(signInRefused()) })
      .mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).resolves.toBe('ok')
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('reads once more after the renewal still running rotates the session', async () => {
    renewal.mockReturnValue(Promise.resolve(renewed(true)).then(r => { rotated++; return r }))
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(signInRefused()).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).resolves.toBe('ok')
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('does not read again when the renewal failed', async () => {
    renewal.mockReturnValue(Promise.resolve(renewed(false)))
    const refusal = signInRefused()
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(refusal).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).rejects.toBe(refusal)
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('does not read again when no renewal rotated the session since it went out, as while the banner is up', async () => {
    // With the banner up the client starts no renewal: a second read would carry
    // the same refused sign-in and add one more denial to the gateway's audit log.
    const refusal = signInRefused()
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(refusal).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).rejects.toBe(refusal)
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('does not count a rotation from before the read went out', async () => {
    rotated = 3
    const refusal = signInRefused()
    const read = vi.fn<() => Promise<string>>().mockRejectedValueOnce(refusal).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).rejects.toBe(refusal)
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('tries one more time only, so a sign-in that stays refused ends as a failed read', async () => {
    const read = vi.fn<() => Promise<string>>().mockImplementation(() => {
      rotated++
      return Promise.reject(signInRefused())
    })
    await expect(readAfterRenewal(read)).rejects.toBeInstanceOf(ApiError)
    expect(read).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['a gateway error', () => new Error('502')],
    ['a proxy sign-in page, which no renewal clears', () => new ApiError(403, 'sign in', '', true, true)],
  ])('does not read again after %s', async (_name, failure) => {
    rotated = 1
    const error = failure()
    const read = vi.fn<() => Promise<string>>().mockImplementationOnce(() => { rotated++; return Promise.reject(error) }).mockResolvedValue('ok')
    await expect(readAfterRenewal(read)).rejects.toBe(error)
    expect(read).toHaveBeenCalledTimes(1)
    expect(renewal).not.toHaveBeenCalled()
  })
})
