const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const { resolveImages } = require('../files/librechat-mcp.cjs');

test('select only images from the exact user turn, in requested order', async t => {
  const root = await fs.mkdtemp('/tmp/librechat-images-');
  t.after(() => fs.rm(root, { recursive: true }));
  const user = '0123456789abcdef01234567';
  const headers = {
    'x-librechat-user-id': user,
    'x-librechat-conversation-id': 'chat',
    'x-librechat-parent-message-id': 'turn',
  };
  const files = [{ type: 'application/pdf' }];
  await fs.mkdir(root + '/' + user);
  for (let i = 1; i <= 4; i++) {
    await fs.writeFile(root + '/' + user + '/test ' + i, String(i));
    files.push({ type: 'image/png', filepath: '/images/' + user + '/test%20' + i });
  }
  const messages = { async findOne(query) {
    assert.deepEqual(query, { user, conversationId: 'chat', messageId: 'turn', isCreatedByUser: true });
    return { files };
  }};
  const read = numbers => resolveImages(messages, headers, numbers, root);
  assert.deepEqual(await read([4, 1, 3, 2]), ['NA==', 'MQ==', 'Mw==', 'Mg==']);
  await assert.rejects(read([5]));
  await assert.rejects(resolveImages(messages, {}, [1], root));
  files[1].filepath = '/images/other/test%201';
  await assert.rejects(read([1]));
  files[1].filepath = '/images/' + user + '/..%2Fother';
  await assert.rejects(read([1]));
});
