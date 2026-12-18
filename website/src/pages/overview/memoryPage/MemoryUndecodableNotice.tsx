/**
 * Names the global memory folder's files that are not valid UTF-8, under the
 * memory page header. Every markdown reader skips such a file and only the
 * gateway log says so, so this is where the user learns which file to fix.
 * The names come from the store stats the page already reads (same query key,
 * so one request): `undecodable_files`, relative to the memory folder, and
 * `undecodable_files_more`, how many more the capped list leaves out. Once
 * memory has migrated, a boot no longer imports a file, so the fix also says to
 * run the manual migration after the re-save.
 */
import { useTranslation } from 'react-i18next'
import ErrorNotice from '../../../components/ErrorNotice'
import { fmtNumber } from '../../../i18n/format'
import { useVectorStats } from '../useVectorMemoryState'

export function MemoryUndecodableNotice({ gate }: {
  /** The page's leave guard: the hand-off asks before it drops a draft below. */
  gate: (proceed: () => void) => void
}) {
  const { t } = useTranslation()
  const stats = useVectorStats().data
  const files = stats?.undecodable_files ?? []
  const more = stats?.undecodable_files_more ?? 0
  const listed = more > 0 ? [...files, t('memoryPage.undecodable_files_more', { more: fmtNumber(more) })] : files
  const fix = stats?.migrated ? 'memoryPage.undecodable_files_fix_migrated' : 'memoryPage.undecodable_files_fix'
  return (
    <ErrorNotice
      impact="partial"
      testId="memory-undecodable-files"
      title={t('memoryPage.undecodable_files_title')}
      message={files.length > 0 ? t(fix, { files: listed.join(', ') }) : null}
      askAgent
      gate={gate}
    />
  )
}
