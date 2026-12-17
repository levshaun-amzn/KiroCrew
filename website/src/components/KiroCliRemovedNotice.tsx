import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'

import { api, type KasBundleStatus } from '../api/client'
import { i18nT } from '../i18n/t'
import { Btn } from './ui'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'

/** Same cache entry the engine notice and the Agent Harness engine card read. */
const STATUS_QUERY_KEY = ['kas-bundle'] as const
const AGENT_HARNESS_PATH = '/settings/agent'

/**
 * The one-time notice that this release no longer uses Kiro CLI: Kiro Crew runs its
 * own bundled Kiro Agent engine, and a saved Kiro CLI choice now runs on it. The
 * gateway decides who sees it (`kiro_cli_removed_notice` on `GET /api/kas-bundle`:
 * the owner of an install that used Kiro CLI before the upgrade, until the owner
 * closes it once for the whole install). See the
 * the-kiro-cli-removal-is-announced-once-per-install entry in docs/decisions.
 *
 * Never during first run: it waits until `onboarded` with no first-run chapter
 * open, and a tab that showed a chapter closes it unseen, because a fresh install
 * has no Kiro CLI setup to change. Any close (Got it, the settings link, Escape)
 * closes it for good.
 */
export default function KiroCliRemovedNotice({ onboarded, firstRunActive }: {
  onboarded: boolean
  firstRunActive: boolean
}) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [closed, setClosed] = useState(false)
  const gotIt = useRef<HTMLButtonElement>(null)
  // A tab that showed a first-run chapter: that install is new here.
  const sawFirstRun = useRef(firstRunActive)
  if (firstRunActive) sawFirstRun.current = true
  const statusQuery = useQuery<KasBundleStatus>({
    queryKey: STATUS_QUERY_KEY,
    queryFn: () => api.kasBundleStatus(),
    retry: false,
  })
  const dismissMut = useMutation({
    mutationFn: () => api.kiroCliRemovedNoticeDismiss(),
    onSuccess: () => {
      qc.setQueryData<KasBundleStatus | undefined>(STATUS_QUERY_KEY, prev =>
        prev ? { ...prev, kiro_cli_removed_notice: false } : prev)
    },
  })
  const pending = statusQuery.data?.kiro_cli_removed_notice === true
  const { mutate } = dismissMut

  useEffect(() => {
    if (onboarded && !firstRunActive && pending && sawFirstRun.current && !closed) {
      setClosed(true)
      mutate()
    }
  }, [onboarded, firstRunActive, pending, closed, mutate])

  const open = onboarded && !firstRunActive && pending && !sawFirstRun.current && !closed
  const close = () => {
    setClosed(true)
    mutate()
  }

  return (
    <Dialog open={open} onOpenChange={next => { if (!next) close() }}>
      <DialogContent
        maxWidth={480}
        aria-describedby="kiro-cli-removed-notice-desc"
        data-testid="kiro-cli-removed-notice"
        // "Got it" is the expected answer, so it takes the first focus.
        onOpenAutoFocus={event => { event.preventDefault(); gotIt.current?.focus() }}
      >
        <DialogHeader>
          <DialogTitle>{i18nT('components.kiroCliRemovedNotice.title')}</DialogTitle>
        </DialogHeader>
        <DialogBody className="flex flex-col gap-2">
          <DialogDescription id="kiro-cli-removed-notice-desc" className="text-[13px] text-text">
            {i18nT('components.kiroCliRemovedNotice.engine')}
          </DialogDescription>
          <p className="m-0 text-[13px] leading-relaxed text-text">
            {i18nT('components.kiroCliRemovedNotice.setup')}
          </p>
        </DialogBody>
        <DialogFooter className="justify-between">
          <Btn
            type="button"
            onClick={() => { close(); navigate(AGENT_HARNESS_PATH) }}
            data-testid="kiro-cli-removed-notice-settings"
          >
            {i18nT('components.kiroCliRemovedNotice.open_settings')}
          </Btn>
          <Btn ref={gotIt} type="button" primary onClick={close} data-testid="kiro-cli-removed-notice-ok">
            {i18nT('components.kiroCliRemovedNotice.got_it')}
          </Btn>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
