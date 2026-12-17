// LibreChat sends turn identifiers to MCP, but no attachment bytes. Keep the
// database connection and local image reads inside the LibreChat pod.
const http = require('node:http');
const fs = require('node:fs/promises');
const path = require('node:path');

async function resolveImages(messages, headers, numbers, root = '/images') {
  const user = headers['x-librechat-user-id'];
  const conversationId = headers['x-librechat-conversation-id'];
  // The assistant response is the MCP message. Its parent is the user turn.
  const messageId = headers['x-librechat-parent-message-id'];
  if (!/^[a-f0-9]{24}$/.test(user) || !conversationId || !messageId) {
    throw new Error('Missing LibreChat turn');
  }
  const message = await messages.findOne(
    { user, conversationId, messageId, isCreatedByUser: true },
    { projection: { files: 1 } },
  );
  const images = message?.files?.filter(file => file.type?.startsWith('image/')) ?? [];
  const resolved = [];
  for (const number of numbers) {
    const file = images[number - 1];
    const prefix = '/images/' + user + '/';
    if (!file?.filepath?.startsWith(prefix)) throw new Error('Missing image');
    const name = decodeURIComponent(file.filepath.slice(prefix.length).split('?')[0]);
    if (!name || name === '.' || name === '..' || path.basename(name) !== name) {
      throw new Error('Invalid image path');
    }
    const directory = path.join(root, user);
    const filename = await fs.realpath(path.join(directory, name));
    if (path.dirname(filename) !== directory || (await fs.stat(filename)).size > 10 * 1024 * 1024) {
      throw new Error('Invalid image');
    }
    resolved.push(await fs.readFile(filename, 'base64'));
  }
  return resolved;
}

function start(messages) {
  http.createServer(async (req, res) => {
    if (req.url !== '/mcp' || req.method !== 'POST') return res.writeHead(405).end();
    let call;
    try {
      const chunks = [];
      // LibreChat sends indices. Only the resolved request needs room for Base64.
      let size = 0;
      for await (const chunk of req) {
        size += chunk.length;
        if (size > 4 * 1024 * 1024) return res.writeHead(413).end();
        chunks.push(chunk);
      }
      let body = Buffer.concat(chunks);
      call = JSON.parse(body);
      const args = call.params?.arguments;
      const refs = args?.reference_images;
      if (call.method === 'tools/call' && call.params.name === 'generate_image' &&
          Array.isArray(refs) && refs.length > 0 && refs.length <= 4 &&
          refs.every(n => Number.isSafeInteger(n) && n > 0)) {
        args.reference_images = await resolveImages(messages, req.headers, refs);
        body = Buffer.from(JSON.stringify(call));
      }
      const upstream = http.request('http://mcp-gateway.mordor.svc.cluster.local:8080/mcp', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Content-Length': body.length,
          'Accept': 'application/json, text/event-stream',
          'X-LibreChat-User-Email': req.headers['x-librechat-user-email'] || '',
          ...(req.headers['mcp-protocol-version'] && {
            'MCP-Protocol-Version': req.headers['mcp-protocol-version'],
          }),
        },
      }, response => {
        res.writeHead(response.statusCode, response.headers);
        response.pipe(res);
      });
      upstream.on('error', () => res.headersSent ? res.destroy() : res.writeHead(502).end());
      res.on('close', () => upstream.destroy());
      upstream.end(body);
    } catch {
      if (call?.method !== 'tools/call') return res.writeHead(400).end();
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({
        jsonrpc: '2.0', id: call.id,
        result: { isError: true, content: [{ type: 'text',
          text: 'Cannot read those images. Attach images up to 10 MiB each to this message and use 1-based image numbers.',
        }] },
      }));
    }
  }).listen(8081, '127.0.0.1');
}

function main() {
  const { MongoClient } = require('mongodb');
  const client = new MongoClient('mongodb://librechat-mongodb:27017/LibreChat', {
    auth: { username: 'librechat', password: process.env.MONGODB_PASSWORD },
    serverSelectionTimeoutMS: 5000,
  });
  start(client.db().collection('messages'));
}

module.exports = { resolveImages };
