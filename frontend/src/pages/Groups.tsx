import '../styles/operations.css'
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, type Group, type Target } from '../api/client'
import AppCard from '../components/ui/AppCard'
import IconButton from '../components/IconButton'
import { Button } from '../components/ui/button'
import { useConfirm } from '../components/confirm-context'
import MultiSelectList from '../components/MultiSelectList'
import { Plus, Pencil, Trash2 } from 'lucide-react'
import { formatLocalDateTime } from '../lib/dates'

export default function GroupsPage() {
  const confirm = useConfirm()
  const qc = useQueryClient()
  const { data: groups } = useQuery({ queryKey: ['groups'], queryFn: api.listGroups })
  const { data: targets } = useQuery({ queryKey: ['targets'], queryFn: api.listTargets })

  const [showEditor, setShowEditor] = useState(false)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [form, setForm] = useState<{ name: string; description: string }>({ name: '', description: '' })

  const createMut = useMutation({
    mutationFn: api.createGroup,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['groups'] })
      setShowEditor(false)
      setForm({ name: '', description: '' })
    },
  })
  const updateMut = useMutation({
    mutationFn: ({ id, body }: { id: number; body: { name?: string; description?: string | null } }) => api.updateGroup(id, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['groups'] })
      setEditingId(null)
      setShowEditor(false)
    },
  })
  const deleteMut = useMutation({
    mutationFn: (id: number) => api.deleteGroup(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['groups'] }),
  })

  // Selection for membership/tag management
  const [selectedTargetIds, setSelectedTargetIds] = useState<number[]>([])
  const [selectedMemberIds, setSelectedMemberIds] = useState<number[]>([])
  const [availableFilter, setAvailableFilter] = useState('')
  const [membersFilter, setMembersFilter] = useState('')
  const [draftMembers, setDraftMembers] = useState<number[] | null>(null)

  const { data: groupWithTargets, isError } = useQuery({
    queryKey: ['group', editingId, 'targets'],
    queryFn: () => api.getGroupTargets(editingId!),
    enabled: editingId !== null,
  })

  const serverTargetIds = useMemo(
    () => (groupWithTargets?.targets ?? []).map((target) => target.id),
    [groupWithTargets],
  )

  const workingMemberIds = draftMembers ?? serverTargetIds

  const saveMembership = useMutation({
    mutationFn: async (id: number) => {
      const toAdd = workingMemberIds.filter((targetId) => !serverTargetIds.includes(targetId))
      const toRemove = serverTargetIds.filter((targetId) => !workingMemberIds.includes(targetId))
      if (toAdd.length) await api.addTargetsToGroup(id, toAdd)
      if (toRemove.length) await api.removeTargetsFromGroup(id, toRemove)
    },
    onSettled: (_, __, id) => {
      qc.invalidateQueries({ queryKey: ['group', id, 'targets'] })
      qc.invalidateQueries({ queryKey: ['targets'] })
      qc.invalidateQueries({ queryKey: ['tags'] })
      qc.invalidateQueries({ queryKey: ['protection'] })
    },
  })

  // Clear selection when switching groups or reloading membership.
  useEffect(() => {
    setDraftMembers(null)
    setSelectedTargetIds([])
    setSelectedMemberIds([])
  }, [editingId, serverTargetIds])

  // Derived lists for transfer UI (use workingMemberIds)
  const currentMembers: Target[] = (targets ?? []).filter((t) => workingMemberIds.includes(t.id))
  const availableTargets: Target[] = (targets ?? []).filter((t) => !workingMemberIds.includes(t.id))

  useEffect(() => {
    if (!showEditor && editingId == null) setForm({ name: '', description: '' })
  }, [showEditor, editingId])

  function editGroup(group: Group) {
    saveMembership.reset()
    setEditingId(group.id)
    setForm({ name: group.name, description: group.description ?? '' })
    setAvailableFilter('')
    setMembersFilter('')
    setShowEditor(true)
  }

  // Cancel editing helper
  function cancelEditing(): void {
    setEditingId(null)
    setForm({ name: '', description: '' })
    setShowEditor(false)
  }

  // Escape key to cancel edit
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape' && (showEditor || editingId !== null)) {
        e.preventDefault()
        cancelEditing()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [showEditor, editingId])

  return (
    <div className="operations space-y-6">
      <header>
        <div>
          <h1 className="text-2xl font-semibold">Groups</h1>
          <p className="text-sm text-muted-foreground">Organize targets by group.</p>
        </div>
        <IconButton
          variant="accent"
          aria-label="Add Group"
          onClick={() => {
            setEditingId(null)
            setForm({ name: '', description: '' })
            setShowEditor(true)
          }}
        >
          <Plus className="h-4 w-4" aria-hidden="true" /> Add Group
        </IconButton>
      </header>

      {(showEditor || editingId !== null) && (
        <AppCard title={editingId ? 'Edit Group' : 'Create Group'}>
          <form
            className="grid gap-4 sm:grid-cols-2"
            onSubmit={async (e) => {
              e.preventDefault()
              const payload = { name: form.name, description: form.description || null }
              if (editingId) {
                if (draftMembers && groupWithTargets && !isError) {
                  try {
                    await saveMembership.mutateAsync(editingId)
                  } catch {
                    return
                  }
                }
                updateMut.mutate({ id: editingId, body: payload })
              } else {
                createMut.mutate(payload)
              }
            }}
          >
            <label className="grid gap-1">
              <span className="text-sm">Name</span>
              <input
                className="border rounded px-3 py-2"
                autoFocus
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                required
              />
            </label>
            <label className="grid gap-1">
              <span className="text-sm">Description</span>
              <input
                className="border rounded px-3 py-2"
                value={form.description}
                onChange={(e) => setForm({ ...form, description: e.target.value })}
                placeholder="Optional"
              />
            </label>
            {editingId !== null && (
              <div className="sm:col-span-2 border-t pt-4">
                <h2 className="mb-3 font-semibold">Manage Membership</h2>
                <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-start">
                  <label className="grid gap-1 md:col-span-3">
                    <span className="text-sm">Group</span>
                    <select
                      className="border rounded px-3 py-2 bg-background"
                      value={editingId}
                      onChange={(e) => {
                        const selected = groups?.find((group) => group.id === Number(e.target.value))
                        if (selected) editGroup(selected)
                      }}
                      aria-label="Group"
                    >
                      {(groups ?? []).map((g: Group) => (
                        <option key={g.id} value={g.id}>{g.name}</option>
                      ))}
                    </select>
                  </label>

                  {isError ? (
                    <p role="alert">Group membership unavailable.</p>
                  ) : !groupWithTargets ? (
                    <p role="status">Loading members…</p>
                  ) : (
                    <>
                      {/* Left: Available targets */}
                      <div className="grid gap-2">
                        <label className="grid gap-1">
                          <span className="text-sm">Available targets</span>
                          <input
                            className="border rounded px-3 py-2"
                            placeholder="Search targets"
                            value={availableFilter}
                            onChange={(e) => setAvailableFilter(e.target.value)}
                            aria-label="Search available targets"
                          />
                        </label>
                        <MultiSelectList
                          ariaLabel="Targets"
                          className="min-h-24 md:min-h-64"
                          options={availableTargets
                            .filter((t) => t.name.toLowerCase().includes(availableFilter.toLowerCase()))
                            .map((t) => ({ value: String(t.id), label: t.name }))}
                          values={selectedTargetIds.map(String)}
                          onChange={(vals) => setSelectedTargetIds(vals.map((v) => Number(v)))}
                          onItemDoubleClick={(val) => {
                            const id = Number(val)
                            if (!Number.isFinite(id)) return
                            setDraftMembers(Array.from(new Set([...workingMemberIds, id])))
                            setSelectedTargetIds([])
                          }}
                        />
                        {availableTargets.filter((t) => t.name.toLowerCase().includes(availableFilter.toLowerCase())).length === 0 && (
                          <div className="text-xs text-muted-foreground">No available targets</div>
                        )}
                      </div>

                      {/* Middle: actions */}
                      <div className="flex flex-wrap md:flex-col justify-center items-center gap-2 self-center">
                        <Button
                          type="button"
                          disabled={selectedTargetIds.length === 0}
                          onClick={() => {
                            setDraftMembers(Array.from(new Set([...workingMemberIds, ...selectedTargetIds])))
                            setSelectedTargetIds([])
                          }}
                        >
                          Add selected →
                        </Button>
                        <Button
                          type="button"
                          variant="outline"
                          disabled={selectedMemberIds.length === 0}
                          onClick={() => {
                            setDraftMembers(workingMemberIds.filter((id) => !selectedMemberIds.includes(id)))
                            setSelectedMemberIds([])
                          }}
                        >
                          ← Remove selected
                        </Button>
                      </div>

                      {/* Right: Members */}
                      <div className="grid gap-2">
                        <label className="grid gap-1">
                          <span className="text-sm">Targets in group</span>
                          <input
                            className="border rounded px-3 py-2"
                            placeholder="Search in group"
                            value={membersFilter}
                            onChange={(e) => setMembersFilter(e.target.value)}
                            aria-label="Search members"
                          />
                        </label>
                        <MultiSelectList
                          ariaLabel="Members"
                          className="min-h-24 md:min-h-64"
                          options={currentMembers
                            .filter((t) => t.name.toLowerCase().includes(membersFilter.toLowerCase()))
                            .map((t) => ({ value: String(t.id), label: t.name }))}
                          values={selectedMemberIds.map(String)}
                          onChange={(vals) => setSelectedMemberIds(vals.map((v) => Number(v)))}
                          onItemDoubleClick={(val) => {
                            const id = Number(val)
                            if (!Number.isFinite(id)) return
                            setDraftMembers(workingMemberIds.filter((m) => m !== id))
                            setSelectedMemberIds([])
                          }}
                        />
                        {currentMembers.filter((t) => t.name.toLowerCase().includes(membersFilter.toLowerCase())).length === 0 && (
                          <div className="text-xs text-muted-foreground">No targets in group</div>
                        )}
                      </div>
                    </>
                  )}
                </div>
              </div>
            )}
            {editingId && saveMembership.isError && (
              <p role="alert" className="sm:col-span-2 text-sm">Could not save membership. Check the current members and try again.</p>
            )}
            <div className="sm:col-span-2 flex items-center gap-2">
              <Button type="submit" disabled={createMut.isPending || updateMut.isPending || saveMembership.isPending}>
                {editingId ? (updateMut.isPending ? 'Saving…' : 'Save') : (createMut.isPending ? 'Creating…' : 'Create Group')}
              </Button>
              <Button type="button" variant="cancel" onClick={cancelEditing}>Cancel</Button>
            </div>
          </form>
        </AppCard>
      )}

      <AppCard title="Existing Groups">
        <table className="min-w-full text-sm">
          <thead className="bg-muted/50 text-left">
            <tr>
              <th className="px-4 py-2">Name</th>
              <th className="px-4 py-2">Description</th>
              <th className="px-4 py-2">Created</th>
              <th className="px-4 py-2 text-right">Actions</th>
            </tr>
          </thead>
          <tbody>
            {(groups ?? []).map((g: Group) => (
              <tr
                key={g.id}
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
                  editGroup(g)
                }}
              >
                <td className="row-title px-4 py-2 w-[25%]">{g.name}</td>
                <td data-label="Description" className="px-4 py-2">{g.description || '—'}</td>
                <td data-label="Created" className="px-4 py-2">{formatLocalDateTime(g.created_at)}</td>
                <td className="px-4 py-2 text-right">
                  <div className="row-actions">
                    <button
                      aria-label="Edit" title="Edit"
                      className="p-2 rounded hover:bg-muted"
                      onClick={() => editGroup(g)}
                    >
                      <Pencil className="h-4 w-4" /><span>Edit</span>
                    </button>
                    <button
                      aria-label="Delete" title="Delete"
                      className="p-2 rounded hover:bg-muted"
                      onClick={async () => {
                        const ok = await confirm({
                          title: 'Delete group',
                          description: `Delete group "${g.name}"? This cannot be undone.`,
                          confirmText: 'Delete group',
                          cancelText: 'Cancel',
                          variant: 'danger',
                        })
                        if (ok) deleteMut.mutate(g.id)
                      }}
                    >
                      <Trash2 className="h-4 w-4 text-red-600" /><span>Delete</span>
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </AppCard>
    </div>
  )
}
