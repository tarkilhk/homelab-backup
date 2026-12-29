import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { api, type Target, type TargetCreate, type TargetTagWithOrigin } from '../api/client'
import { useEffect, useState } from 'react'
import { Button } from '../components/ui/button'
import { Archive, Pencil, Calendar, Check, X, Plus, Tag as TagIcon } from 'lucide-react'
import { formatLocalDateTime } from '../lib/dates'
import AppCard from '../components/ui/AppCard'
import IconButton from '../components/IconButton'
import { Link } from 'react-router-dom'
import { useConfirm } from '../components/confirm-context'
import { toast } from 'sonner'
import { getErrorStatus } from '../lib/errors'

function TargetEditor({ target, close }: { target?: Target; close: () => void }) {
  const qc = useQueryClient()
  const [name, setName] = useState(target?.name ?? '')
  const [profileId, setProfileId] = useState(target?.configured ? target.profile_id ?? '' : '')
  const profiles = useQuery({ queryKey: ['profiles'], queryFn: api.listProfiles })
  const selected = profiles.isError ? undefined : profiles.data?.find((p) => p.profile_id === profileId)
  const probe = useMutation({ mutationFn: api.testPlugin })
  const save = useMutation({
    mutationFn: (body: TargetCreate) => target ? api.updateTarget(target.id, body) : api.createTarget(body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['targets'] })
      close()
    },
  })

  useEffect(() => {
    function handleEscape(event: KeyboardEvent) {
      if (event.key === 'Escape' && !save.isPending) close()
    }
    window.addEventListener('keydown', handleEscape)
    return () => window.removeEventListener('keydown', handleEscape)
  }, [close, save.isPending])

  return (
    <AppCard
      title={target ? 'Edit Target' : 'Create Target'}
      description="Choose an approved connection. Credentials stay on the server."
    >
      <form
        className="grid gap-4 sm:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault()
          if (!selected || !name.trim() || save.isPending) return
          save.mutate({ name: name.trim(), profile_id: selected.profile_id })
        }}
      >
        <label className="grid gap-1">
          <span className="text-sm">Name</span>
          <input
            className="border rounded px-3 py-2"
            value={name}
            onChange={(event) => setName(event.target.value)}
            disabled={save.isPending}
            required
          />
        </label>
        <label className="grid gap-1">
          <span className="text-sm">Approved profile</span>
          <select
            className="min-w-0 border rounded px-3 py-2 bg-background"
            value={selected?.profile_id ?? ''}
            onChange={(event) => {
              setProfileId(event.target.value)
              probe.reset()
              save.reset()
            }}
            disabled={profiles.isError || !profiles.data?.length || save.isPending}
            required
          >
            <option value="" disabled>{profiles.isPending ? 'Loading profiles…' : 'Select a profile…'}</option>
            {profiles.data?.map((p) => (
              <option key={p.profile_id} value={p.profile_id}>{p.profile_id} · {p.plugin_name}</option>
            ))}
          </select>
        </label>
        {profiles.isError ? (
          <div role="alert" className="sm:col-span-2 flex items-center gap-3 text-sm">
            Could not load approved profiles. Check access and retry.
            <Button type="button" size="sm" variant="outline" onClick={() => profiles.refetch()}>Retry</Button>
          </div>
        ) : profiles.data?.length === 0 ? (
          <p role="status" className="sm:col-span-2 text-sm">
            No approved profiles are available. Ask the administrator to configure a source profile.
          </p>
        ) : target && profiles.data && !selected ? (
          <p role="status" className="sm:col-span-2 text-sm">Choose an approved profile to enable backups.</p>
        ) : null}
        <div className="sm:col-span-2 flex flex-wrap items-center gap-2">
          <Button type="submit" disabled={!selected || !name.trim() || save.isPending}>
            {save.isPending ? 'Saving…' : target ? 'Save' : 'Create'}
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={!selected || probe.isPending || save.isPending}
            onClick={() => selected && probe.mutate(selected)}
          >
            {probe.isPending ? 'Testing…' : 'Test connection'}
          </Button>
          <Button type="button" variant="cancel" onClick={close} disabled={save.isPending}>Cancel</Button>
          {selected && probe.isSuccess && (
            <span role="status" className="text-sm">
              {probe.data.ok ? 'Connection verified.' : probe.data.error || 'Connection failed. Check the profile.'}
            </span>
          )}
          {probe.isError && <span role="alert" className="text-sm">Could not test this profile. Check your access and try again.</span>}
          {save.isError && (
            <span role="alert" className="text-sm">
              {getErrorStatus(save.error) === 409
                ? 'Could not save. Choose a unique target name.'
                : 'Could not save. Check your access and chosen profile.'}
            </span>
          )}
        </div>
      </form>
    </AppCard>
  )
}

export default function TargetsPage() {
  const confirm = useConfirm()
  const qc = useQueryClient()
  const { data: targets, isLoading, error } = useQuery({
    queryKey: ['targets'],
    queryFn: api.listTargets,
  })
  const [editor, setEditor] = useState<Target | 'new' | null>(null)

  const archiveMut = useMutation({
    mutationFn: (id: number) => api.deleteTarget(id),
    onError: () => toast.error('Could not archive the target. Refresh the target list and check your access.'),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['targets'] })
      qc.invalidateQueries({ queryKey: ['protection'] })
    },
  })

  // Lazy tag fetching per target for tooltip display
  const [tagsStateByTargetId, setTagsStateByTargetId] = useState<
    Record<number, { status: 'idle' | 'loading' | 'success' | 'error'; data?: TargetTagWithOrigin[] }>
  >({})

  async function ensureTargetTagsLoaded(targetId: number) {
    const current = tagsStateByTargetId[targetId]
    if (current && (current.status === 'loading' || current.status === 'success')) return
    setTagsStateByTargetId((prev) => ({ ...prev, [targetId]: { status: 'loading' } }))
    try {
      const data = await api.listTargetTags(targetId)
      setTagsStateByTargetId((prev) => ({ ...prev, [targetId]: { status: 'success', data } }))
    } catch {
      setTagsStateByTargetId((prev) => ({ ...prev, [targetId]: { status: 'error' } }))
      toast.error('Failed to load target tags')
    }
  }

  // On-demand per-target schedule computation using dedicated endpoint
  const [schedulesByTargetId, setSchedulesByTargetId] = useState<
    Record<number, { status: 'idle' | 'loading' | 'success' | 'error'; names?: string[] }>
  >({})

  useEffect(() => {
    const tlist = targets ?? []
    if (!tlist.length) return
    let cancelled = false
    async function load() {
      // Mark all as loading first
      setSchedulesByTargetId((prev) => {
        const next = { ...prev }
        for (const t of tlist) next[t.id] = { status: 'loading' }
        return next
      })
      try {
        await Promise.all(
          tlist.map(async (t) => {
            try {
              const names = await api.listTargetSchedules(t.id)
              if (cancelled) return
              setSchedulesByTargetId((prev) => ({ ...prev, [t.id]: { status: 'success', names } }))
            } catch {
              if (cancelled) return
              setSchedulesByTargetId((prev) => ({ ...prev, [t.id]: { status: 'error' } }))
            }
          })
        )
      } catch {
        // ignore; individual target errors handled above
      }
    }
    load()
    return () => {
      cancelled = true
    }
  }, [targets])

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold">Targets</h1>
          <p className="text-sm text-muted-foreground">List and create backup targets.</p>
        </div>
        <IconButton
          variant="accent"
          aria-label="Add Target"
          onClick={() => setEditor('new')}
        >
          <Plus className="h-4 w-4" aria-hidden="true" /> Add Target
        </IconButton>
      </div>

      {editor !== null && (
        <TargetEditor
          key={editor === 'new' ? editor : editor.id}
          target={editor === 'new' ? undefined : editor}
          close={() => setEditor(null)}
        />
      )}

      <AppCard title="Existing Targets" className="overflow-x-auto ring-0 hover:ring-0 focus-within:ring-0">
        {isLoading ? (
          <div className="p-4 text-sm text-gray-600">Loading...</div>
        ) : error ? (
          <div role="alert" className="p-4 text-sm text-red-600">Could not load targets. Check your access and reload.</div>
        ) : !targets?.length ? (
          <p className="text-sm text-muted-foreground">No targets yet. Use Add Target to choose an approved profile.</p>
        ) : (
          <table className="min-w-full text-sm">
            <thead className="bg-muted/50 text-left">
              <tr>
                <th className="px-4 py-2">Name</th>
                <th className="px-4 py-2">Profile</th>
                <th className="px-4 py-2">Has Schedule?</th>
                <th className="px-4 py-2">Created</th>
                <th className="px-4 py-2 text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {targets.map((t) => (
                <tr
                  key={t.id}
                  className="border-t align-top hover:bg-muted/30 cursor-pointer"
                  onDoubleClick={(e) => {
                    const target = e.target as HTMLElement
                    let el: HTMLElement | null = target
                    let interactive = false
                    while (el) {
                      const tag = el.tagName?.toLowerCase()
                      if (tag && ['button', 'a', 'input', 'select', 'textarea', 'label', 'svg', 'path'].includes(tag)) { interactive = true; break }
                      if (el.getAttribute && el.getAttribute('role') === 'button') { interactive = true; break }
                      el = el.parentElement
                    }
                    if (interactive) return
                    // Prevent text selection caused by double-click and briefly disable selection on the row
                    e.preventDefault()
                    const row = e.currentTarget as HTMLElement
                    row.classList.add('select-none')
                    try {
                      window.getSelection()?.removeAllRanges()
                    } catch {
                      // Selection cleanup is best-effort.
                    }
                    window.setTimeout(() => row.classList.remove('select-none'), 300)
                    setEditor(t)
                  }}
                >
                  <td className="px-4 py-2 w-[20%]">{t.name}</td>
                  <td className="px-4 py-2 w-[20%]">
                    {t.configured && t.profile_id ? (
                      <>{t.profile_id}<div className="text-xs text-muted-foreground">{t.plugin_name}</div></>
                    ) : (
                      <span className="font-medium text-amber-700 dark:text-amber-300">Unbound · Edit to enable backups</span>
                    )}
                  </td>
                  <td className="px-4 py-2">
                    {(() => {
                      const st = schedulesByTargetId[t.id]
                      if (!st || st.status === 'idle' || st.status === 'loading') return '—'
                      const names = st.names ?? []
                      return names.length ? (
                      <div className="relative group inline-flex items-center">
                        <Check className="h-4 w-4 text-green-600" aria-label="Has schedule" />
                        {/* Tooltip with schedule names */}
                        <div className="pointer-events-none absolute left-5 top-0 -translate-y-2 opacity-0 group-hover:opacity-100 group-hover:-translate-y-3 transition-all duration-150 ease-out z-20">
                          <div className="max-w-xs rounded-md border bg-popover text-popover-foreground shadow-md px-2.5 py-1.5 text-xs leading-relaxed whitespace-pre">
                            {names.join('\n')}
                          </div>
                        </div>
                      </div>
                      ) : (
                        <X className="h-4 w-4 text-red-600" aria-label="No schedule" />
                      )
                    })()}
                  </td>
                  <td className="px-4 py-2">{formatLocalDateTime(t.created_at)}</td>
                  <td className="px-4 py-2 text-right">
                    <div className="flex justify-end gap-2">
                      {/* Tag hover icon with modern tooltip */}
                      <div
                        className="relative group inline-flex items-center"
                        onMouseEnter={() => ensureTargetTagsLoaded(t.id)}
                      >
                        <span className="p-2 rounded text-muted-foreground cursor-default">
                          <TagIcon className="h-4 w-4" aria-hidden="true" />
                        </span>
                        {/* Tooltip */}
                        <div className="pointer-events-none absolute right-8 top-0 -translate-y-2 opacity-0 group-hover:opacity-100 group-hover:-translate-y-3 transition-all duration-150 ease-out z-20">
                          <div className="max-w-xs rounded-md border bg-popover text-popover-foreground shadow-md px-2.5 py-1.5 text-xs leading-relaxed whitespace-pre-wrap">
                            {(() => {
                              const st = tagsStateByTargetId[t.id]
                              if (!st || st.status === 'idle' || st.status === 'loading') return 'Loading tags…'
                              if (st.status === 'error') return 'Failed to load tags'
                              const names = (st.data ?? []).map((tt) => tt.tag.display_name)
                              return names.length ? names.join('  ') : 'No tags'
                            })()}
                          </div>
                        </div>
                      </div>
                      <button
                        aria-label="Edit"
                        className="p-2 rounded hover:bg-muted"
                        onClick={() => setEditor(t)}
                      >
                        <Pencil className="h-4 w-4" />
                      </button>
                      <Link
                        to={`/targets/${t.id}/jobs`}
                        aria-label="Jobs"
                        className="p-2 rounded hover:bg-muted"
                      >
                        <Calendar className="h-4 w-4" />
                      </Link>
                      <button
                        aria-label={`Archive target ${t.name}`}
                        title="Archive target"
                        className="p-2 rounded hover:bg-muted"
                        onClick={async () => {
                          const ok = await confirm({
                            title: 'Archive target',
                            description: `Exclude “${t.name}” from future backups and remove it from active targets? Archiving keeps existing backups and run history.`,
                            confirmText: 'Archive target',
                            cancelText: 'Cancel',
                            variant: 'danger',
                          })
                          if (ok) archiveMut.mutate(t.id)
                        }}
                      >
                        <Archive className="h-4 w-4" />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </AppCard>
    </div>
  )
}
