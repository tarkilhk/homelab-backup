import '../styles/operations.css'
import { useEffect, useMemo, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { STORAGE_KEYS, type ThemeMode, applyAccent, applyTheme, getStoredAccent, setStoredAccent, getResolvedTheme } from '../lib/theme'
import { HexColorPicker } from 'react-colorful'
import AppCard from '../components/ui/AppCard'
import { cn } from '../lib/cn'
import { api, type RetentionDecision, type RetentionPolicy, type RetentionPreviewResult, type RetentionRule } from '../api/client'
import { Button } from '../components/ui/button'
import { toast } from 'sonner'
import { Palette, Archive, TriangleAlert, ShieldCheck, Eye, Trash2, RefreshCcw } from 'lucide-react'
import { useConfirm } from '../components/confirm-context'
import { formatLocalDateTime } from '../lib/dates'
import { getErrorMessage, getErrorStatus } from '../lib/errors'

function normalizePolicyJson(value: string | null | undefined): string | null {
  if (!value) return null
  try {
    return JSON.stringify(JSON.parse(value))
  } catch {
    return value
  }
}

function formatBytes(value?: number | null): string {
  if (value === null || value === undefined || Number.isNaN(value)) return 'Unavailable'
  const units = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']
  let num = Math.max(0, value)
  let unitIdx = 0
  while (num >= 1024 && unitIdx < units.length - 1) {
    num /= 1024
    unitIdx += 1
  }
  const rounded = num >= 100 ? Math.round(num) : Math.round(num * 10) / 10
  return `${rounded} ${units[unitIdx]}`
}

function decisionLabel(decision: RetentionDecision): string {
  switch (decision) {
    case 'keep':
      return 'Keep'
    case 'delete':
      return 'Delete'
    case 'deleted':
      return 'Deleted'
    case 'failed':
      return 'Failed'
  }
}

function decisionBadgeClass(decision: RetentionDecision): string {
  switch (decision) {
    case 'keep':
      return 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
    case 'delete':
      return 'border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300'
    case 'deleted':
      return 'border-sky-500/40 bg-sky-500/10 text-sky-800 dark:text-sky-300'
    case 'failed':
      return 'border-red-500/40 bg-red-500/10 text-red-700 dark:text-red-300'
  }
}

type RetentionErrorState = {
  title: string
  message: string
  nextAction: string
}

export default function OptionsPage() {
  const qc = useQueryClient()
  const confirm = useConfirm()
  const [theme, setTheme] = useState<ThemeMode>('system')
  const [accentLightHex, setAccentLightHex] = useState<string>('#7c3aed')
  const [accentDarkHex, setAccentDarkHex] = useState<string>('#7c3aed')
  const [accentEditingTheme, setAccentEditingTheme] = useState<'light' | 'dark'>(() => getResolvedTheme())
  const [tempAccentHex, setTempAccentHex] = useState<string | null>(null)
  const [showPicker, setShowPicker] = useState<boolean>(false)

  // Retention policy state
  const [retentionEnabled, setRetentionEnabled] = useState<boolean>(false)
  const [dailyWindow, setDailyWindow] = useState<number>(7)
  const [weeklyWindow, setWeeklyWindow] = useState<number>(4)
  const [monthlyWindow, setMonthlyWindow] = useState<number>(6)
  const [previewResult, setPreviewResult] = useState<RetentionPreviewResult | null>(null)
  const [runResult, setRunResult] = useState<RetentionPreviewResult | null>(null)
  const [retentionError, setRetentionError] = useState<RetentionErrorState | null>(null)

  // Fetch current settings
  const { data: settings, isLoading: settingsLoading, isError: settingsUnavailable } = useQuery({
    queryKey: ['settings'],
    queryFn: api.getSettings,
  })

  // Parse retention policy from settings
  useEffect(() => {
    if (settings?.global_retention_policy_json) {
      try {
        const policy: RetentionPolicy = JSON.parse(settings.global_retention_policy_json)
        if (policy.rules && policy.rules.length > 0) {
          setRetentionEnabled(true)
          let nextDaily = 0
          let nextWeekly = 0
          let nextMonthly = 0
          for (const rule of policy.rules) {
            if (rule.unit === 'day') nextDaily = rule.window
            else if (rule.unit === 'week') nextWeekly = rule.window
            else if (rule.unit === 'month') nextMonthly = rule.window
          }
          setDailyWindow(nextDaily)
          setWeeklyWindow(nextWeekly)
          setMonthlyWindow(nextMonthly)
        } else {
          setRetentionEnabled(false)
        }
      } catch {
        setRetentionEnabled(false)
      }
    } else {
      setRetentionEnabled(false)
    }
  }, [settings])

  // Build retention policy JSON from current state
  const buildRetentionPolicyJson = (): string | null => {
    if (!retentionEnabled) return null
    const rules: RetentionRule[] = []
    if (dailyWindow > 0) rules.push({ unit: 'day', window: dailyWindow, keep: 1 })
    if (weeklyWindow > 0) rules.push({ unit: 'week', window: weeklyWindow, keep: 1 })
    if (monthlyWindow > 0) rules.push({ unit: 'month', window: monthlyWindow, keep: 1 })
    if (rules.length === 0) return null
    return JSON.stringify({ rules })
  }

  const retentionIsDirty =
    normalizePolicyJson(buildRetentionPolicyJson()) !==
    normalizePolicyJson(settings?.global_retention_policy_json)

  // Save settings mutation
  const saveSettingsMut = useMutation({
    mutationFn: () => api.updateSettings({ global_retention_policy_json: buildRetentionPolicyJson() }),
    onSuccess: () => {
      setPreviewResult(null)
      setRunResult(null)
      setRetentionError(null)
      qc.invalidateQueries({ queryKey: ['settings'] })
      toast.success('Retention settings saved')
    },
    onError: (err) => {
      toast.error(`Failed to save settings: ${getErrorMessage(err)}`)
    },
  })

  const previewCleanupMut = useMutation({
    mutationFn: () => api.previewRetention(),
    onMutate: () => {
      setPreviewResult(null)
      setRunResult(null)
      setRetentionError(null)
    },
    onSuccess: (data) => {
      setPreviewResult(data)
    },
    onError: (err) => {
      const message = getErrorMessage(err)
      setPreviewResult(null)
      setRetentionError({
        title: 'Preview failed',
        message,
        nextAction:
          getErrorStatus(err) === 403
            ? 'Check your permissions or sign in again before previewing cleanup.'
            : 'Run Preview Cleanup again to retry.',
      })
      toast.error(`Failed to preview cleanup: ${message}`)
    },
  })

  const runCleanupMut = useMutation({
    mutationFn: ({ previewId }: { previewId: string; reconciliation: boolean }) => api.runRetention(previewId),
    onMutate: () => {
      setRetentionError(null)
    },
    onSuccess: (data, request) => {
      setPreviewResult(null)
      setRunResult(data)
      qc.invalidateQueries({ queryKey: ['settings'] })
      if (data.failed_count > 0) {
        toast.error(`Cleanup finished with ${data.failed_count} failed ${data.failed_count === 1 ? 'item' : 'items'}`)
      } else if (data.suspension_reason) {
        toast.warning('Cleanup did not run because retention is suspended')
      } else if (request.reconciliation) {
        toast.success('Reconciliation finished. Review the cleanup result.')
      } else {
        toast.success(`Deleted ${data.delete_count} ${data.delete_count === 1 ? 'backup' : 'backups'}`)
      }
    },
    onError: (err) => {
      const status = getErrorStatus(err)
      if (status === 409) {
        setPreviewResult(null)
        setRunResult(null)
        setRetentionError({
          title: 'Preview is stale',
          message: 'Backups or retention policy changed since this preview was generated. No backups were deleted.',
          nextAction: 'Run Preview Cleanup again to review current eligibility before confirming cleanup.',
        })
        toast.error('Preview is stale. Run Preview Cleanup again before deleting.')
        return
      }
      const message = getErrorMessage(err)
      setRetentionError({
        title: 'Cleanup failed',
        message,
        nextAction:
          status === 403
            ? 'Check your permissions or sign in again before retrying cleanup.'
            : 'Run Preview Cleanup again to check current backup state before retrying.',
      })
      toast.error(`Failed to run cleanup: ${message}`)
    },
  })

  const reconcileCount = previewResult?.reconcile_count ?? 0
  const reconcileOnly = reconcileCount > 0 && previewResult?.delete_count === 0
  const interrupted = `${reconcileCount} interrupted ${reconcileCount === 1 ? 'deletion' : 'deletions'}`
  const canRunCleanup = Boolean(
    previewResult &&
      !retentionIsDirty &&
      !previewResult.suspension_reason &&
      (previewResult.delete_count > 0 || reconcileOnly) &&
      !saveSettingsMut.isPending &&
      !previewCleanupMut.isPending &&
      !runCleanupMut.isPending,
  )

  const handleRequestCleanup = async () => {
    if (!previewResult || !canRunCleanup) return
    const deleteBytes = previewResult.items
      .filter((item) => item.decision === 'delete')
      .reduce((sum, item) => sum + item.bytes, 0)
    const countLabel = `${previewResult.delete_count} ${previewResult.delete_count === 1 ? 'backup' : 'backups'}`
    const keepLabel = `${previewResult.keep_count} ${previewResult.keep_count === 1 ? 'backup' : 'backups'}`
    const description = [
      reconcileOnly
        ? 'No additional backup files will be deleted.'
        : `Permanently delete ${countLabel} (${formatBytes(deleteBytes)}) from this preview?`,
    ]
    if (reconcileCount > 0) {
      description.push(
        `Reconcile ${interrupted}. Intact backup files in these interrupted operations are kept. If a file is already gone, its remaining metadata may be removed and its expiry recorded.`,
      )
    } else {
      description.push(`Keep ${keepLabel} (${formatBytes(previewResult.held_bytes)} held).`)
    }
    description.push(`Preview ${previewResult.preview_id} observed at ${formatLocalDateTime(previewResult.observed_at)} (policy ${previewResult.policy_revision}).`)
    if (!reconcileOnly) description.push('Deleted backup files cannot be recovered. Run history records remain.')
    const accepted = await confirm({
      title: reconcileOnly ? 'Reconcile interrupted cleanup' : 'Confirm retention cleanup',
      description: description.join('\n\n'),
      confirmText: reconcileOnly
        ? `Reconcile ${reconcileCount} ${reconcileCount === 1 ? 'item' : 'items'}`
        : `Delete ${countLabel}`,
      cancelText: 'Cancel',
      variant: reconcileOnly ? 'default' : 'danger',
    })
    if (accepted) {
      runCleanupMut.mutate({ previewId: previewResult.preview_id, reconciliation: reconcileCount > 0 })
    }
  }

  // Two curated palettes tuned for each theme (pastel for light, vivid for dark)
  const lightPalette = useMemo(() => ([
    { name: 'Blue', hex: '#93c5fd' },
    { name: 'Green', hex: '#86efac' },
    { name: 'Teal', hex: '#99f6e4' },
    { name: 'Orange', hex: '#fdba74' },
    { name: 'Purple', hex: '#c4b5fd' },
    { name: 'Red', hex: '#fca5a5' },
  ]), [])
  const darkPalette = useMemo(() => ([
    { name: 'Blue', hex: '#3b82f6' },
    { name: 'Green', hex: '#22c55e' },
    { name: 'Teal', hex: '#14b8a6' },
    { name: 'Orange', hex: '#f59e0b' },
    { name: 'Purple', hex: '#8b5cf6' },
    { name: 'Red', hex: '#ef4444' },
  ]), [])
  const palette = accentEditingTheme === 'light' ? lightPalette : darkPalette

  useEffect(() => {
    const t = (localStorage.getItem(STORAGE_KEYS.theme) as ThemeMode | null) ?? 'system'
    const light = getStoredAccent('light')
    const dark = getStoredAccent('dark')
    setTheme(t)
    setAccentLightHex(light)
    setAccentDarkHex(dark)
    // Apply the resolved theme's accent (applyTheme already does this, but ensure on mount)
    applyAccent(getResolvedTheme(t) === 'light' ? light : dark)
  }, [])

  // Keep the editing theme in sync with the chosen theme (and OS for system)
  useEffect(() => {
    const resolved = getResolvedTheme(theme)
    setAccentEditingTheme(resolved)
    // Update when system preference changes
    if (theme === 'system') {
      const m = window.matchMedia('(prefers-color-scheme: dark)')
      const onChange = () => setAccentEditingTheme(getResolvedTheme('system'))
      m.addEventListener?.('change', onChange)
      return () => m.removeEventListener?.('change', onChange)
    }
  }, [theme])

  const saveTheme = (next: ThemeMode) => {
    setTheme(next)
    localStorage.setItem(STORAGE_KEYS.theme, next)
    applyTheme(next)
    setAccentEditingTheme(getResolvedTheme(next))
  }

  const saveAccent = (nextHex: string, forTheme: 'light' | 'dark') => {
    if (forTheme === 'light') setAccentLightHex(nextHex)
    else setAccentDarkHex(nextHex)
    setStoredAccent(forTheme, nextHex, theme)
  }

  const customHex = accentEditingTheme === 'light' ? accentLightHex : accentDarkHex
  const isLockedByTheme = theme !== 'system'
  const isCustomSelected = useMemo(() => {
    const paletteHexes = palette.map((p) => p.hex.toLowerCase())
    return !paletteHexes.includes(customHex.toLowerCase())
  }, [palette, customHex])

  return (
    <div className="operations space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Options</h1>
        <p className="text-sm text-muted-foreground">Manage backup retention and appearance.</p>
      </div>

      {/* ═══════════════════════════════════════════════════════════════════════
          DATA MANAGEMENT SECTION
          ═══════════════════════════════════════════════════════════════════════ */}
      <section aria-labelledby="data-heading">
        {/* Section header */}
        <div className="flex items-center gap-3 mb-5">
          <div className="flex items-center justify-center h-10 w-10 rounded-xl bg-accent/10 shrink-0">
            <Archive className="h-5 w-5 text-accent" />
          </div>
          <div>
            <h2 id="data-heading" className="text-lg font-semibold tracking-tight">Data Management</h2>
            <p className="text-sm text-muted-foreground">Set how long you want to keep backups</p>
          </div>
        </div>

        {/* Retention Policy */}
        <AppCard title="Backup Retention">
          <div className="mb-5 flex items-start gap-3 rounded-xl border border-border/70 bg-muted/30 p-4 text-sm">
            <ShieldCheck aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600 dark:text-emerald-400" />
            <div>
              <p className="font-semibold">Protected floor</p>
              <p className="mt-1 text-muted-foreground">
                Retention always keeps at least the 2 newest verified backups per target (when available), the last proven recovery point, and held copies. Free-space pressure never lowers this floor.
              </p>
            </div>
          </div>
          {settingsUnavailable ? (
            <p role="alert" className="text-sm">Could not load retention settings. Check your access and reload.</p>
          ) : settingsLoading ? (
            <div className="text-sm text-muted-foreground">Loading...</div>
          ) : (
            <div className="space-y-5">
              {/* Enable toggle */}
              <div className="flex items-center justify-between">
                <label className="inline-flex items-center gap-3 cursor-pointer group">
                  <div className="relative">
                    <input
                      type="checkbox"
                      className="sr-only peer"
                      checked={retentionEnabled}
                      onChange={(e) => setRetentionEnabled(e.target.checked)}
                    />
                    <div className="w-11 h-6 bg-muted rounded-full peer peer-focus-visible:ring-2 peer-checked:bg-accent transition-colors"></div>
                    <div className="absolute left-0.5 top-0.5 w-5 h-5 bg-white rounded-full shadow-sm transition-transform peer-checked:translate-x-5"></div>
                  </div>
                  <span className="text-sm font-medium group-hover:text-foreground transition-colors">Configure a retention policy</span>
                </label>
              </div>

              {retentionEnabled && (
                <div className="grid gap-4 lg:grid-cols-3 pt-2">
                  {/* Daily */}
                  <div className="rounded-xl border bg-card/50 p-4 space-y-3">
                    <div className="flex items-center gap-2">
                      <div className="h-2 w-2 rounded-full bg-blue-400"></div>
                      <label htmlFor="retention-daily" className="text-sm font-semibold">Daily</label>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-sm text-muted-foreground">Keep</span>
                      <input
                        id="retention-daily"
                        type="number"
                        min={0}
                        max={365}
                        className="w-20 border rounded-lg px-2 py-1.5 text-sm bg-background focus:ring-2 focus:ring-accent/50 focus:border-accent outline-none transition-shadow"
                        value={dailyWindow}
                        onChange={(e) => setDailyWindow(Math.max(0, parseInt(e.target.value) || 0))}
                      />
                      <span className="text-sm text-muted-foreground">days</span>
                    </div>
                    <p className="text-xs text-muted-foreground">One backup per day</p>
                  </div>

                  {/* Weekly */}
                  <div className="rounded-xl border bg-card/50 p-4 space-y-3">
                    <div className="flex items-center gap-2">
                      <div className="h-2 w-2 rounded-full bg-amber-400"></div>
                      <label htmlFor="retention-weekly" className="text-sm font-semibold">Weekly</label>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-sm text-muted-foreground">Keep</span>
                      <input
                        id="retention-weekly"
                        type="number"
                        min={0}
                        max={52}
                        className="w-20 border rounded-lg px-2 py-1.5 text-sm bg-background focus:ring-2 focus:ring-accent/50 focus:border-accent outline-none transition-shadow"
                        value={weeklyWindow}
                        onChange={(e) => setWeeklyWindow(Math.max(0, parseInt(e.target.value) || 0))}
                      />
                      <span className="text-sm text-muted-foreground">weeks</span>
                    </div>
                    <p className="text-xs text-muted-foreground">One backup per week</p>
                  </div>

                  {/* Monthly */}
                  <div className="rounded-xl border bg-card/50 p-4 space-y-3">
                    <div className="flex items-center gap-2">
                      <div className="h-2 w-2 rounded-full bg-violet-400"></div>
                      <label htmlFor="retention-monthly" className="text-sm font-semibold">Monthly</label>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-sm text-muted-foreground">Keep</span>
                      <input
                        id="retention-monthly"
                        type="number"
                        min={0}
                        max={120}
                        className="w-20 border rounded-lg px-2 py-1.5 text-sm bg-background focus:ring-2 focus:ring-accent/50 focus:border-accent outline-none transition-shadow"
                        value={monthlyWindow}
                        onChange={(e) => setMonthlyWindow(Math.max(0, parseInt(e.target.value) || 0))}
                      />
                      <span className="text-sm text-muted-foreground">months</span>
                    </div>
                    <p className="text-xs text-muted-foreground">One backup per month</p>
                  </div>
                </div>
              )}

              {retentionEnabled && (
                <div className="rounded-xl border border-accent/20 bg-accent/5 p-4 text-sm">
                  <p className="font-medium text-foreground flex items-center gap-2">
                    <svg className="h-4 w-4 text-accent" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
                    </svg>
                    Policy Summary
                  </p>
                  <p className="text-muted-foreground mt-2 leading-relaxed">
                    {dailyWindow > 0 && <span className="inline-flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-blue-400"></span> {dailyWindow} daily backups</span>}
                    {dailyWindow > 0 && (weeklyWindow > 0 || monthlyWindow > 0) && <span className="mx-2 text-border">•</span>}
                    {weeklyWindow > 0 && <span className="inline-flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-amber-400"></span> {weeklyWindow} weekly backups</span>}
                    {weeklyWindow > 0 && monthlyWindow > 0 && <span className="mx-2 text-border">•</span>}
                    {monthlyWindow > 0 && <span className="inline-flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-violet-400"></span> {monthlyWindow} monthly backups</span>}
                    {dailyWindow === 0 && weeklyWindow === 0 && monthlyWindow === 0 && 'No retention rules configured — all backups will be kept.'}
                  </p>
                  <p className="text-muted-foreground mt-2 text-xs">
                    A backup can satisfy multiple tiers. Preview before confirming manual cleanup.
                  </p>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-3 pt-2">
                <Button
                  type="button"
                  disabled={saveSettingsMut.isPending || previewCleanupMut.isPending || runCleanupMut.isPending}
                  onClick={() => saveSettingsMut.mutate()}
                  className="min-w-[160px]"
                >
                  {saveSettingsMut.isPending ? 'Saving...' : 'Save Retention Settings'}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  disabled={
                    retentionIsDirty ||
                    saveSettingsMut.isPending ||
                    previewCleanupMut.isPending ||
                    runCleanupMut.isPending
                  }
                  onClick={() => previewCleanupMut.mutate()}
                  className="inline-flex items-center gap-2"
                  title={retentionIsDirty ? 'Save retention settings before previewing cleanup' : 'Preview retention cleanup'}
                >
                  <Eye className="h-4 w-4" aria-hidden="true" />
                  {previewCleanupMut.isPending ? 'Previewing...' : 'Preview Cleanup'}
                </Button>
              </div>

              {retentionIsDirty && (
                <p role="status" className="text-xs text-muted-foreground">
                  Save retention settings before previewing or running cleanup.
                </p>
              )}

              {previewCleanupMut.isPending && (
                <div role="status" className="rounded-xl border border-border/70 bg-muted/30 p-4 text-sm text-muted-foreground">
                  Evaluating retention policy and verifying backup copies...
                </div>
              )}

              {runCleanupMut.isPending && (
                <div role="status" className="rounded-xl border border-border/70 bg-muted/30 p-4 text-sm text-muted-foreground">
                  Running retention cleanup for preview {previewResult?.preview_id}...
                </div>
              )}

              {retentionError && (
                <div role="alert" className="flex items-start gap-3 rounded-xl border border-red-500/40 bg-red-500/10 p-4 text-sm">
                  <TriangleAlert aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 text-red-600 dark:text-red-400" />
                  <div className="space-y-1">
                    <p className="font-semibold">{retentionError.title}</p>
                    <p>{retentionError.message}</p>
                    <p className="text-muted-foreground">{retentionError.nextAction}</p>
                  </div>
                </div>
              )}

              {(previewResult || runResult) && (() => {
                const activeResult = previewResult ?? runResult!
                const isPreview = previewResult !== null
                const targetDecision = isPreview ? 'delete' : 'deleted'
                const affectedBytes = activeResult.items
                  .filter((item) => item.decision === targetDecision)
                  .reduce((sum, item) => sum + item.bytes, 0)

                return (
                  <div className="rounded-xl border border-border/80 bg-card/50 p-4 space-y-4">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div>
                        <h3 className="text-base font-semibold">
                          {isPreview ? 'Cleanup Preview' : 'Cleanup Result'}
                        </h3>
                        <dl className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground tabular-nums">
                          <div className="inline-flex flex-wrap gap-1">
                            <dt>Observed:</dt>
                            <dd className="text-foreground">{formatLocalDateTime(activeResult.observed_at)}</dd>
                          </div>
                          <div className="inline-flex flex-wrap gap-1">
                            <dt>Preview ID:</dt>
                            <dd className="font-mono text-foreground">{activeResult.preview_id}</dd>
                          </div>
                          <div className="inline-flex flex-wrap gap-1">
                            <dt>Policy revision:</dt>
                            <dd className="font-mono text-foreground">{activeResult.policy_revision}</dd>
                          </div>
                        </dl>
                      </div>
                      {isPreview && (
                        <Button
                          type="button"
                          variant={reconcileOnly ? 'outline' : 'cancel'}
                          disabled={!canRunCleanup}
                          onClick={handleRequestCleanup}
                          className="inline-flex items-center gap-2"
                        >
                          {reconcileOnly
                            ? <RefreshCcw className="h-4 w-4" aria-hidden="true" />
                            : <Trash2 className="h-4 w-4" aria-hidden="true" />}
                          {runCleanupMut.isPending ? 'Running...' : reconcileOnly ? 'Reconcile Cleanup' : 'Run Cleanup'}
                        </Button>
                      )}
                    </div>

                    {activeResult.suspension_reason && (
                      <div role="alert" className="flex items-start gap-3 rounded-xl border border-amber-500/40 bg-amber-500/10 p-3.5 text-sm">
                        <TriangleAlert aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 text-amber-600 dark:text-amber-400" />
                        <div className="space-y-1">
                          <p className="font-semibold">Cleanup is suspended</p>
                          <p>{activeResult.suspension_reason}</p>
                          <p className="text-muted-foreground">
                            Existing backups remain untouched and storage may grow. Resolve this condition, then run Preview Cleanup again.
                          </p>
                        </div>
                      </div>
                    )}

                    <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6 tabular-nums">
                      <div className="rounded-lg border bg-background/70 p-3">
                        <dt className="text-xs text-muted-foreground">Targets</dt>
                        <dd className="mt-1 text-base font-semibold">{activeResult.targets_processed}</dd>
                      </div>
                      <div className="rounded-lg border bg-background/70 p-3">
                        <dt className="text-xs text-muted-foreground">Kept</dt>
                        <dd className="mt-1 text-base font-semibold">{activeResult.keep_count}</dd>
                      </div>
                      <div className="rounded-lg border bg-background/70 p-3">
                        <dt className="text-xs text-muted-foreground">
                          {isPreview ? 'Eligible to delete' : runCleanupMut.variables?.reconciliation ? 'Recorded deletions' : 'Deleted'}
                        </dt>
                        <dd className="mt-1 text-base font-semibold">
                          {activeResult.delete_count}
                          {affectedBytes > 0 && (
                            <span className="ml-1.5 text-xs font-normal text-muted-foreground">
                              ({formatBytes(affectedBytes)})
                            </span>
                          )}
                        </dd>
                      </div>
                      <div className="rounded-lg border bg-background/70 p-3">
                        <dt className="text-xs text-muted-foreground">Held bytes</dt>
                        <dd className="mt-1 text-base font-semibold">{formatBytes(activeResult.held_bytes)}</dd>
                      </div>
                      <div className="rounded-lg border bg-background/70 p-3">
                        <dt className="text-xs text-muted-foreground">Free space</dt>
                        <dd className="mt-1 text-base font-semibold">{formatBytes(activeResult.free_bytes)}</dd>
                      </div>
                      <div className="rounded-lg border bg-background/70 p-3">
                        <dt className="text-xs text-muted-foreground">Failures</dt>
                        <dd className={cn('mt-1 text-base font-semibold', activeResult.failed_count > 0 && 'text-red-600 dark:text-red-400')}>
                          {activeResult.failed_count}
                        </dd>
                      </div>
                    </dl>

                    {activeResult.failed_count > 0 && (
                      <div role="alert" className="flex items-start gap-3 rounded-xl border border-red-500/40 bg-red-500/10 p-3.5 text-sm">
                        <TriangleAlert aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 text-red-600 dark:text-red-400" />
                        <div className="space-y-1">
                          <p className="font-semibold">
                            {activeResult.failed_count} {activeResult.failed_count === 1 ? 'backup item' : 'backup items'} failed
                          </p>
                          <p>
                            An interrupted deletion may have removed a file before its metadata was updated. Run history is preserved. Inspect the failed backup IDs and reasons below, resolve storage or verification issues, then run Preview Cleanup again.
                          </p>
                        </div>
                      </div>
                    )}

                    {isPreview && !activeResult.suspension_reason && reconcileCount > 0 && (
                      <p role="status" className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3.5 py-2.5 text-sm">
                        Reconcile {interrupted}. {reconcileOnly
                          ? 'No additional backup files will be deleted.'
                          : 'This will also delete the eligible backups listed in this preview.'}
                      </p>
                    )}

                    {isPreview && !activeResult.suspension_reason && activeResult.delete_count === 0 && !reconcileOnly && (
                      <p role="status" className="rounded-lg border border-border/70 bg-muted/30 px-3.5 py-2.5 text-sm text-muted-foreground">
                        No backups are eligible for deletion. Review the reasons below.
                      </p>
                    )}

                    {!isPreview && !activeResult.suspension_reason && activeResult.failed_count === 0 && (
                      <p role="status" className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-sm">
                        {runCleanupMut.variables?.reconciliation
                          ? 'Reconciliation finished. Review each result below.'
                          : `Deleted ${activeResult.delete_count} ${activeResult.delete_count === 1 ? 'backup' : 'backups'}.`}{' '}
                        Run Preview Cleanup if you want to check current eligibility.
                      </p>
                    )}

                    {activeResult.items.length === 0 ? (
                      <p className="text-sm text-muted-foreground">No backup copies were found to evaluate.</p>
                    ) : (
                      <div className="rounded-lg border">
                        <table className="w-full text-sm">
                          <thead>
                            <tr className="border-b bg-muted/30 text-left text-xs text-muted-foreground">
                              <th className="px-3 py-2 font-medium">Backup ID</th>
                              <th className="px-3 py-2 font-medium">Target ID</th>
                              <th className="px-3 py-2 font-medium">Size</th>
                              <th className="px-3 py-2 font-medium">Decision</th>
                              <th className="px-3 py-2 font-medium">Reason</th>
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-border/60">
                            {activeResult.items.map((item) => (
                              <tr key={`${item.target_id}-${item.id}`}>
                                <td data-label="Backup ID" className="px-3 py-2 font-mono tabular-nums">{item.id}</td>
                                <td data-label="Target ID" className="px-3 py-2 font-mono tabular-nums">{item.target_id}</td>
                                <td data-label="Size" className="px-3 py-2 tabular-nums">{formatBytes(item.bytes)}</td>
                                <td data-label="Decision" className="px-3 py-2">
                                  <span className={cn('inline-flex rounded-full border px-2 py-0.5 text-xs font-medium', decisionBadgeClass(item.decision))}>
                                    {decisionLabel(item.decision)}
                                  </span>
                                </td>
                                <td data-label="Reason" className="px-3 py-2 font-mono text-xs">{item.reason}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                )
              })()}
            </div>
          )}
        </AppCard>
      </section>

      {/* ═══════════════════════════════════════════════════════════════════════
          APPEARANCE SECTION
          ═══════════════════════════════════════════════════════════════════════ */}
      <section aria-labelledby="appearance-heading">
        {/* Section header */}
        <div className="flex items-center gap-3 mb-5">
          <div className="flex items-center justify-center h-10 w-10 rounded-xl bg-accent/10 shrink-0">
            <Palette className="h-5 w-5 text-accent" />
          </div>
          <div>
            <h2 id="appearance-heading" className="text-lg font-semibold tracking-tight">Appearance</h2>
            <p className="text-sm text-muted-foreground">Customize the look and feel of the application</p>
          </div>
        </div>

        <div className="grid gap-6 lg:grid-cols-2">
          {/* Theme */}
          <AppCard title="Theme" description="Choose how the app looks">
            <div className="grid grid-cols-3 gap-3 max-w-md">
              {(['light','dark','system'] as ThemeMode[]).map((m) => (
                <label key={m} className="block">
                  <input
                    type="radio"
                    name="theme"
                    className="sr-only peer"
                    checked={theme === m}
                    onChange={() => saveTheme(m)}
                  />
                  <div
                    className={cn(
                      'rounded-xl border px-2 py-3 text-sm font-medium text-center peer-focus-visible:outline-2 cursor-pointer select-none',
                      'hover:bg-[hsl(var(--accent)/.08)]',
                      theme === m && 'ring-2 ring-accent bg-[hsl(var(--accent)/.10)]'
                    )}
                    aria-pressed={theme === m}
                  >
                    {m.charAt(0).toUpperCase() + m.slice(1)}
                  </div>
                </label>
              ))}
            </div>
          </AppCard>

          {/* Accent */}
          <AppCard
            title="Accent color"
            description="Used for buttons and badges"
            headerRight={
              <div className="inline-flex items-center gap-2">
                <span className="rounded-full border border-[hsl(var(--accent)/.35)] bg-[hsl(var(--accent)/.12)] text-[hsl(var(--accent))] px-2 py-0.5 text-xs">Preview</span>
                <button className="btn-primary rounded-md px-3 py-1 text-xs shadow">Primary</button>
              </div>
            }
          >
            <div className="flex items-center gap-3 flex-wrap">
              {isLockedByTheme ? (
                <div className="text-xs text-muted-foreground">
                  Editing {accentEditingTheme} accent (based on selected theme)
                </div>
              ) : (
                <div className="inline-flex rounded-md border overflow-hidden">
                  {(['light','dark'] as const).map((tKey) => (
                    <button
                      key={tKey}
                      type="button"
                      onClick={() => setAccentEditingTheme(tKey)}
                      className={cn(
                        'px-3 py-1.5 text-xs font-medium',
                        accentEditingTheme === tKey ? 'bg-[hsl(var(--accent)/.12)] text-foreground' : 'bg-background text-muted-foreground'
                      )}
                      aria-pressed={accentEditingTheme === tKey}
                    >
                      {tKey === 'light' ? 'Light accent' : 'Dark accent'}
                    </button>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap gap-2">
                {palette.map((c) => (
                  <button
                    key={c.hex}
                    aria-label={c.name}
                    title={c.name}
                    className="h-9 w-9 rounded-full ring-2 ring-transparent cursor-pointer shadow-sm data-[active=true]:ring-foreground data-[active=true]:ring-offset-2 data-[active=true]:ring-offset-background"
                    style={{ background: c.hex }}
                    data-active={!showPicker && customHex.toLowerCase() === c.hex.toLowerCase()}
                    onClick={() => {
                      // Selecting a preset should deselect custom and close picker without saving custom temp
                      if (showPicker) {
                        setShowPicker(false)
                        setTempAccentHex(null)
                      }
                      saveAccent(c.hex, accentEditingTheme)
                    }}
                  />
                ))}
                {/* Custom pill (moved to the end/right) */}
                <button
                  type="button"
                  aria-label="Custom color"
                  title="Custom"
                  className={cn(
                    'h-9 inline-flex whitespace-nowrap items-center gap-2 rounded-full border px-3 text-sm font-medium cursor-pointer ring-2 ring-transparent',
                    'hover:bg-[hsl(var(--accent)/.08)]',
                    (showPicker || isCustomSelected) && 'ring-foreground ring-offset-2 ring-offset-background bg-[hsl(var(--accent)/.10)]'
                  )}
                  onClick={() => {
                    setShowPicker((prev) => {
                      const next = !prev
                      if (next) setTempAccentHex(customHex)
                      else setTempAccentHex(null)
                      return next
                    })
                  }}
                >
                  <span
                    className="h-4 w-4 rounded-full shadow-sm"
                    style={{ background: customHex }}
                  />
                  <span>Custom</span>
                </button>
              </div>
            </div>
            {showPicker && (
              <div className="mt-4 grid gap-2 sm:grid-cols-[auto_1fr] items-start">
                <HexColorPicker
                  color={tempAccentHex ?? customHex}
                  onChange={(hex) => {
                    setTempAccentHex(hex)
                    // Preview only if editing theme is currently active
                    if (getResolvedTheme(theme) === accentEditingTheme) {
                      applyAccent(hex)
                    }
                  }}
                />
                <div className="sm:ml-4">
                  <div className="text-xs text-muted-foreground">Selected ({accentEditingTheme}): {tempAccentHex ?? customHex}</div>
                  <div className="mt-2 inline-flex items-center gap-2">
                    <span className="rounded-full border border-[hsl(var(--accent)/.35)] bg-[hsl(var(--accent)/.12)] text-[hsl(var(--accent))] px-2 py-0.5 text-xs">Preview</span>
                    <button className="btn-primary rounded-md px-3 py-1 text-xs shadow">Primary</button>
                  </div>
                  <div className="mt-3 flex gap-2">
                    <button
                      className="rounded-md px-3 py-1 text-xs border border-red-500/30 bg-red-500/10 text-red-600 hover:bg-red-500/15"
                      onClick={() => {
                        // Revert preview to stored accent of active theme
                        const resolved = getResolvedTheme(theme)
                        const stored = getStoredAccent(resolved)
                        applyAccent(stored)
                        setTempAccentHex(null)
                        setShowPicker(false)
                      }}
                    >
                      Cancel
                    </button>
                    <button
                      className="btn-primary rounded-md px-3 py-1 text-xs shadow"
                      onClick={() => {
                        if (tempAccentHex) {
                          saveAccent(tempAccentHex, accentEditingTheme)
                        }
                        setTempAccentHex(null)
                        setShowPicker(false)
                      }}
                    >
                      Save
                    </button>
                  </div>
                </div>
              </div>
            )}
          </AppCard>
        </div>
      </section>
    </div>
  )
}
