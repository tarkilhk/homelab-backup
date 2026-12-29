/**
 * Default MSW request handlers for tests.
 * These provide baseline mock responses that can be overridden in individual tests.
 */
import { http, HttpResponse } from 'msw'

// Default timestamp for consistent test data
const nowIso = new Date().toISOString()

// Default mock data
const defaultBackups = [
  {
    artifact_path: '/backups/pihole/2025-01-15/pihole-backup-20250115T120000.zip',
    target_slug: 'pihole',
    date: '2025-01-15',
    plugin_name: 'pihole',
    file_size: 1024000,
    modified_at: nowIso,
    metadata_source: 'sidecar',
  },
  {
    artifact_path: '/backups/postgresql/2025-01-16/postgresql-dump-20250116T130000.sql',
    target_slug: 'postgresql',
    date: '2025-01-16',
    plugin_name: 'postgresql',
    file_size: 2048000,
    modified_at: nowIso,
    metadata_source: 'inferred',
  },
  {
    artifact_path: '/backups/unknown/2025-01-17/unknown-backup-20250117T140000.tar.gz',
    target_slug: 'unknown',
    date: '2025-01-17',
    plugin_name: null,
    file_size: 512000,
    modified_at: nowIso,
    metadata_source: 'inferred',
  },
]

const defaultTargets = [
  { id: 1, name: 'Primary Pihole', slug: 'pihole', plugin_name: 'pihole', profile_id: 'primary-dns', configured: true, group_id: null, created_at: nowIso, updated_at: nowIso },
  { id: 2, name: 'Secondary Pihole', slug: 'pihole-secondary', plugin_name: 'pihole', profile_id: 'secondary-dns', configured: true, group_id: null, created_at: nowIso, updated_at: nowIso },
  { id: 3, name: 'PostgreSQL DB', slug: 'postgresql', plugin_name: 'postgresql', profile_id: 'database', configured: true, group_id: null, created_at: nowIso, updated_at: nowIso },
]

const defaultPlugins = [
  { key: 'pihole', name: 'Pi-hole', version: '1.0.0', restore_capability: 'manual' },
  { key: 'postgresql', name: 'PostgreSQL', version: '1.0.0', restore_capability: 'automatic' },
  { key: 'mysql', name: 'MySQL', version: '1.0.0', restore_capability: 'partial' },
]

export const handlers = [
  // List available backups
  http.get('/api/v1/backups/from-disk', () => {
    return HttpResponse.json(defaultBackups)
  }),

  // List targets
  http.get('/api/v1/targets/', () => {
    return HttpResponse.json(defaultTargets)
  }),

  http.get('/api/v1/plugins/profiles', () =>
    HttpResponse.json(defaultTargets.map(({ plugin_name, profile_id }) => ({ plugin_name, profile_id }))),
  ),

  // List plugins
  http.get('/api/v1/plugins', () => {
    return HttpResponse.json(defaultPlugins)
  }),
]
