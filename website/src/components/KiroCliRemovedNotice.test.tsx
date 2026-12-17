import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../test/helpers'
import KiroCliRemovedNotice from './KiroCliRemovedNotice'
import { api, type KasBundleStatus } from '../api/client'

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kasBundleStatus: vi.fn(),
      kiroCliRemovedNoticeDismiss: vi.fn(),
    },
  }
})

const kasBundleStatus = vi.mocked(api.kasBundleStatus)
const dismiss = vi.mocked(api.kiroCliRemovedNoticeDismiss)

function status(notice: boolean): KasBundleStatus {
  return {
    enabled: true,
    pinned_version: '0.66.33',
    runs_version: '0.66.33',
    installed: null,
    installing: false,
    progress: { done: 0, total: 0 },
    error: '',
    route: null,
    kiro_cli_removed_notice: notice,
  }
}

describe('KiroCliRemovedNotice', () => {
  beforeEach(() => {
    kasBundleStatus.mockReset()
    dismiss.mockReset()
    dismiss.mockResolvedValue({ kiro_cli_removed_notice: false })
  })

  it('shows once to an install that used Kiro CLI and closes for good on Got it', async () => {
    kasBundleStatus.mockResolvedValue(status(true))
    renderWithProviders(<KiroCliRemovedNotice onboarded firstRunActive={false} />)
    const dialog = await screen.findByTestId('kiro-cli-removed-notice')
    expect(dialog.textContent).toMatch(/no longer uses Kiro CLI/)
    expect(dialog.textContent).toMatch(/Kiro Agent/)
    expect(dialog.textContent).toMatch(/Agent Harness/)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('kiro-cli-removed-notice-ok')))
    fireEvent.click(screen.getByTestId('kiro-cli-removed-notice-ok'))
    await waitFor(() => expect(dismiss).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull())
  })

  it('shows nothing when the gateway does not ask for it', async () => {
    kasBundleStatus.mockResolvedValue(status(false))
    renderWithProviders(<KiroCliRemovedNotice onboarded firstRunActive={false} />)
    await waitFor(() => expect(kasBundleStatus).toHaveBeenCalled())
    expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull()
    expect(dismiss).not.toHaveBeenCalled()
  })

  it('never shows during first run, and a tab that ran first run closes it unseen', async () => {
    kasBundleStatus.mockResolvedValue(status(true))
    const { rerender } = renderWithProviders(<KiroCliRemovedNotice onboarded={false} firstRunActive />)
    await waitFor(() => expect(kasBundleStatus).toHaveBeenCalled())
    expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull()
    rerender(<KiroCliRemovedNotice onboarded firstRunActive={false} />)
    await waitFor(() => expect(dismiss).toHaveBeenCalledTimes(1))
    expect(screen.queryByTestId('kiro-cli-removed-notice')).toBeNull()
  })

  it('the settings link closes it too', async () => {
    kasBundleStatus.mockResolvedValue(status(true))
    renderWithProviders(<KiroCliRemovedNotice onboarded firstRunActive={false} />)
    fireEvent.click(await screen.findByTestId('kiro-cli-removed-notice-settings'))
    await waitFor(() => expect(dismiss).toHaveBeenCalledTimes(1))
  })
})
