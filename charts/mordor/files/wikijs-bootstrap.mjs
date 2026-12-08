import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { randomBytes } from 'node:crypto'
import { setTimeout as delay } from 'node:timers/promises'
import pg from '/wiki/backend/node_modules/pg/lib/index.js'

// Wiki.js creates and migrates its own schema before we configure the seeded site.
const wiki = spawn(process.execPath, ['--no-experimental-webstorage', 'backend'], {
  env: {
    ...process.env,
    WIKI_BIND_IP: '127.0.0.1',
    WIKI_PORT: '3001',
    ADMIN_EMAIL: 'bootstrap@wikijs.invalid',
    ADMIN_PASS: randomBytes(32).toString('hex')
  },
  stdio: 'inherit'
})
const stopped = once(wiki, 'exit')

try {
  const deadline = Date.now() + 180_000
  while (true) {
    if (wiki.exitCode !== null || wiki.signalCode !== null) {
      throw new Error('Wiki.js exited while preparing the database')
    }
    if (Date.now() >= deadline) {
      throw new Error('Timed out waiting for Wiki.js to prepare the database')
    }
    const response = await fetch('http://127.0.0.1:3001/_ready', {
      signal: AbortSignal.timeout(2000)
    }).catch(() => null)
    await response?.body?.cancel()
    if (response?.ok) break
    await delay(1000)
  }
} finally {
  wiki.kill()
  const killTimer = setTimeout(() => wiki.kill('SIGKILL'), 10000)
  await stopped
  clearTimeout(killTimer)
}

const db = new pg.Client({
  host: process.env.DB_HOST,
  port: Number(process.env.DB_PORT),
  user: process.env.DB_USER,
  password: process.env.DB_PASS,
  database: process.env.DB_NAME,
  connectionTimeoutMillis: 5000
})

// Authelia registers a callback with this ID. Wiki.js's API generates its own IDs,
// so configure the strategy and the site in a single transaction before serving traffic.
const strategyId = '34050641-0d61-4b2a-857f-db0285262728'
const oidcConfig = {
  issuer: process.env.OIDC_ISSUER,
  clientId: 'wikijs',
  clientSecret: process.env.OIDC_CLIENT_SECRET,
  useDiscovery: true,
  scopes: 'openid profile email groups',
  requireVerifiedEmail: true,
  mapGroups: true,
  groupsClaim: 'groups',
  unassignMissingGroups: true
}

await db.connect()
try {
  await db.query('BEGIN')
  const { rows: [site] } = await db.query(
    "SELECT id, config FROM public.sites WHERE hostname = '*' FOR UPDATE"
  )
  if (!site) throw new Error('Wiki.js did not create its default site')

  const { rowCount: administrators } = await db.query(
    `UPDATE public.groups
     SET name = 'media-admin'
     WHERE id = (SELECT (value->>'rootAdminGroupId')::uuid FROM public.settings WHERE key = 'auth')
       AND permissions @> '["manage:system"]'::jsonb`
  )
  if (administrators !== 1) throw new Error('Wiki.js administrator group is missing')

  await db.query(
    `INSERT INTO public.authentication (id, module, "displayName", "isEnabled", registration, config)
     VALUES ($1, 'oidc', 'Authelia', true, true, $2)
     ON CONFLICT (id) DO UPDATE SET "displayName" = EXCLUDED."displayName", "isEnabled" = true,
       registration = true, config = authentication.config || EXCLUDED.config`,
    [strategyId, oidcConfig]
  )

  const { rows: localStrategies } = await db.query(
    "SELECT id FROM public.authentication WHERE module = 'local'"
  )
  const localIds = new Set(localStrategies.map(({ id }) => id))
  const authStrategies = (site.config.authStrategies ?? [])
    .filter(({ id }) => id !== strategyId && !localIds.has(id))
  authStrategies.unshift({ id: strategyId, order: 0, isVisible: true })

  await db.query(
    'UPDATE public.sites SET config = config || $2::jsonb WHERE id = $1',
    [site.id, { authStrategies, auth: { ...site.config.auth, hideLocal: true } }]
  )
  await db.query(
    `UPDATE public.settings SET value = value || '{"trustProxy":true}'::jsonb WHERE key = 'security'`
  )
  const { rowCount: targets } = await db.query(
    `UPDATE public.storage SET "isEnabled" = true, config = config || $2::jsonb
     WHERE "siteId" = $1 AND module = 's3'`,
    [site.id, {
      endpoint: process.env.S3_ENDPOINT,
      bucket: process.env.S3_BUCKET,
      region: process.env.S3_REGION,
      forcePathStyle: true
    }]
  )
  if (targets !== 1) throw new Error('Wiki.js did not register its S3 storage target')
  await db.query('COMMIT')
} catch (error) {
  await db.query('ROLLBACK')
  throw error
} finally {
  await db.end()
}
