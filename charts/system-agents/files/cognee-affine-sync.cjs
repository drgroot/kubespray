const { createHash } = require('node:crypto');
const { readFile } = require('node:fs/promises');
const { createRequire } = require('node:module');

const requireAffine = createRequire('/app/package.json');
const { PrismaClient } = requireAffine('@prisma/client');
const Y = requireAffine('yjs');
const completedRuns = new Set(['PipelineRunCompleted', 'PipelineRunAlreadyCompleted']);

async function workspacePages(database, workspaceId) {
  const { root, blocked } = await database.$transaction(async (tx) => {
    await tx.$executeRaw`SET TRANSACTION READ ONLY`;
    const root = await tx.$queryRaw`
      SELECT snapshots.blob FROM snapshots JOIN workspaces ON workspaces.id = snapshots.workspace_id
      WHERE snapshots.workspace_id = ${workspaceId} AND snapshots.guid = ${workspaceId}
      UNION ALL
      SELECT updates.blob FROM updates JOIN workspaces ON workspaces.id = updates.workspace_id
      WHERE updates.workspace_id = ${workspaceId} AND updates.guid = ${workspaceId}
    `;
    const blocked = await tx.$queryRaw`
      SELECT page_id FROM workspace_pages WHERE workspace_id = ${workspaceId} AND blocked
    `;
    return { root, blocked };
  }, { isolationLevel: 'RepeatableRead' });

  // The workspace root tracks membership and Trash. Page rows can outlive removal from the workspace.
  const doc = new Y.Doc();
  try {
    for (const { blob } of root) Y.applyUpdate(doc, blob);
    const pages = doc.getMap('meta').get('pages');
    if (!(pages instanceof Y.Array)) throw new Error('Workspace page inventory is missing');
    const blockedIds = new Set(blocked.map(({ page_id }) => page_id));
    const active = new Map();
    for (const page of pages.toJSON()) {
      if (typeof page?.id !== 'string' || !page.id) throw new Error('Invalid page in workspace inventory');
      if (page.id !== workspaceId && !page.trash && !blockedIds.has(page.id)) {
        active.set(page.id, page.title);
      }
    }
    return active;
  } finally {
    doc.destroy();
  }
}

async function request(url, options, timeout = 30_000) {
  const response = await fetch(url, { ...options, redirect: 'error', signal: AbortSignal.timeout(timeout) });
  if (!response.ok) {
    await response.body?.cancel();
    throw new Error(`${options.method} ${url.pathname} returned HTTP ${response.status}`);
  }
  const body = await response.text();
  return body ? JSON.parse(body) : null;
}

function cognee(method, path, payload, timeout) {
  const headers = { 'X-Api-Key': process.env.COGNEE_API_KEY };
  let body = payload;
  if (payload && !(payload instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(payload);
  }
  return request(new URL(`${process.env.COGNEE_API_URL}${path}`), { method, headers, body }, timeout);
}

async function affineMcp(url, token, method, params) {
  const response = await request(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
    body: JSON.stringify({ jsonrpc: '2.0', id: 1, method, params }),
  });
  if (!response?.result || response.error) throw new Error(`AFFiNE ${method} failed`);
  return response.result;
}

async function managedDocuments(datasetPath, workspaceId) {
  const documents = new Map();
  const limit = 100;
  for (let offset = 0; ; offset += limit) {
    const rows = await cognee('GET', `${datasetPath}/data?limit=${limit}&offset=${offset}`);
    for (const row of rows) {
      const source = row.externalMetadata?.affine_source;
      if (source?.workspace_id !== workspaceId) continue;
      if (typeof source.doc_id !== 'string' || documents.has(source.doc_id)) {
        throw new Error('Invalid or duplicate AFFiNE metadata in Cognee');
      }
      documents.set(source.doc_id, row);
    }
    if (rows.length < limit) return documents;
  }
}

async function syncWorkspace(database, workspace, token) {
  const pages = await workspacePages(database, workspace.id);
  const mcpUrl = new URL(`/api/workspaces/${encodeURIComponent(workspace.id)}/mcp`, process.env.AFFINE_MCP_URL);
  const catalog = await affineMcp(mcpUrl, token, 'tools/list');
  if (!catalog.tools?.some(({ name }) => name === 'read_document')) {
    throw new Error('AFFiNE MCP did not offer read_document');
  }

  const { id: datasetId } = await cognee('POST', '/datasets', { name: workspace.dataset });
  const datasetPath = `/datasets/${datasetId}`;
  const managed = await managedDocuments(datasetPath, workspace.id);
  const stats = { added: 0, updated: 0, unchanged: 0, removed: 0, failed: 0 };

  async function remove(item) {
    const receipt = await cognee('DELETE', `${datasetPath}/data/${item.id}`, undefined, 120_000);
    if (receipt?.dataRemaining === true) throw new Error('Cognee did not remove the document');
    stats.removed += 1;
  }

  for (const [docId, title] of pages) {
    const item = managed.get(docId);
    try {
      const result = await affineMcp(mcpUrl, token, 'tools/call', {
        name: 'read_document', arguments: { docId },
      });
      const parts = result.content?.filter(({ type }) => type === 'text') ?? [];
      const markdown = parts.map(({ text }) => text).join('\n');
      if (result.isError === true && markdown === `Doc with id ${docId} not found.`) {
        // AFFiNE also returns this for denied reads. Drop any previously indexed copy.
        if (item) await remove(item);
        continue;
      }
      if (result.isError || parts.length === 0) throw new Error('AFFiNE did not return document content');

      const pageUrl = new URL(`/workspace/${encodeURIComponent(workspace.id)}/${encodeURIComponent(docId)}`, process.env.AFFINE_WEB_URL);
      const content = `Title: ${title || docId}\nSource: ${pageUrl}\n\n${markdown}\n`;
      const digest = createHash('md5').update(content).digest('hex');
      const storedNodeset = item?.externalMetadata?.node_set;
      const nodesetChanged = workspace.nodeset &&
        !(storedNodeset?.length === 1 && storedNodeset[0] === workspace.nodeset);
      if (item?.contentHash === digest && !nodesetChanged) {
        stats.unchanged += 1;
        continue;
      }

      const form = new FormData();
      form.set('data', new Blob([content], { type: 'text/markdown' }), `affine-${encodeURIComponent(docId)}.md`);
      if (nodesetChanged) form.set('node_set', workspace.nodeset);
      if (item) {
        const query = new URLSearchParams({ dataset_id: datasetId, data_id: item.id });
        const update = await cognee('PATCH', `/update?${query}`, form, 900_000);
        if (!['incremental', 'full_rebuild', 'unchanged'].includes(update?.status)) {
          throw new Error('Cognee did not confirm the document update');
        }
        stats.updated += 1;
      } else {
        form.set('datasetId', datasetId);
        form.set('external_metadata', JSON.stringify([{ affine_source: {
          workspace_id: workspace.id, doc_id: docId, url: pageUrl.href,
        } }]));
        const added = await cognee('POST', '/add', form, 120_000);
        if (!completedRuns.has(added?.status) || !added.data_ids?.length) {
          throw new Error('Cognee did not confirm the document was added');
        }
        stats.added += 1;
      }
    } catch (error) {
      console.error(`${workspace.name}/${docId}: ${error.message}`);
      stats.failed += 1;
    }
  }

  for (const [docId, item] of managed) {
    if (!pages.has(docId)) {
      try {
        await remove(item);
      } catch (error) {
        console.error(`${workspace.name}/${docId}: ${error.message}`);
        stats.failed += 1;
      }
    }
  }

  // Check stored item status so an interrupted add or update is indexed on the next run.
  const current = await managedDocuments(datasetPath, workspace.id);
  if (current.size > 0) {
    const ids = new Set([...current.values()].map(({ id }) => id));
    const hasPending = async () => {
      const status = await cognee('GET', `${datasetPath}/processing-status`);
      return status.items.some(({ id, completed }) => ids.has(id) && !completed);
    };
    if (await hasPending()) {
      const runs = await cognee('POST', '/cognify', { dataset_ids: [datasetId], run_in_background: false }, 900_000);
      if (!completedRuns.has(runs?.[datasetId]?.status) || await hasPending()) {
        throw new Error('Cognee did not confirm indexing completion');
      }
    }
  }
  console.log(`${workspace.name} → ${workspace.dataset}: ${JSON.stringify(stats)}`);
  return stats.failed === 0;
}

async function main() {
  const workspaces = JSON.parse(await readFile('/config/workspaces.json', 'utf8'));
  const database = new PrismaClient();
  try {
    for (const workspace of workspaces) {
      try {
        const token = (await readFile(`/credentials/${workspace.tokenFile}`, 'utf8')).trim();
        if (!await syncWorkspace(database, workspace, token)) process.exitCode = 1;
      } catch (error) {
        console.error(`${workspace.name}: ${error.message}`);
        process.exitCode = 1;
      }
    }
  } finally {
    await database.$disconnect();
  }
}

main().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
