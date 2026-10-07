import test from 'node:test';
import assert from 'node:assert/strict';
import { toChat, translate } from './responses.mjs';

async function stream(chunks, suffix = 'data: [DONE]\n\n') {
  const bytes = new TextEncoder().encode(chunks.map(c => `data: ${JSON.stringify(c)}\n\n`).join('') + suffix);
  return new ReadableStream({ start(c) { for (let i = 0; i < bytes.length; i += 7) c.enqueue(bytes.slice(i, i + 7)); c.close(); } });
}
test('four images remain four native images in order, with accompanying text', () => {
  const input = [{ role: 'user', content: [{ type: 'input_text', text: 'look' }, ...[1, 2, 3, 4].map(n => ({ type: 'input_image', image_url: `data:image/png;base64,${n}` }))] }];
  assert.deepEqual(toChat({ input }).chat.messages[0].content.map(p => p.type), ['text', ...Array(4).fill('image_url')]);
  assert.equal(toChat({ input }).chat.messages[0].content[4].image_url.url, 'data:image/png;base64,4');
});
test('parallel calls share one assistant turn and preserve result ownership', () => {
  const input = [1, 2].map(n => ({ type: 'function_call', name: 'lookup', call_id: `c${n}`, arguments: '{}' }));
  input.push(...[2, 1].map(n => ({ type: 'function_call_output', call_id: `c${n}`, output: String(n) })));
  const messages = toChat({ input }).chat.messages;
  assert.equal(messages[0].tool_calls.length, 2);
  assert.equal(messages[1].tool_call_id, 'c2');
  assert.equal(messages[2].content, '1');
});
test('stateless unsupported inputs do not silently lose context', () => {
  for (const body of [{ previous_response_id: 'r', input: 'hi' }, { input: [{ type: 'unknown' }] }, { input: 'hi', tools: [{ type: 'computer_use' }] }])
    assert.throws(() => toChat(body));
});
test('provider search is delegated per request without dropping explicit restrictions', () => {
  assert.equal(toChat({ model: 'mimo', input: 'hi', tools: [{ type: 'web_search' }] }).chat.model, 'mimo-search');
  assert.equal(toChat({ model: 'mimo', input: 'hi' }).chat.model, 'mimo');
  assert.throws(() => toChat({ model: 'mimo', input: 'hi', tools: [{ type: 'web_search', filters: { allowed_domains: ['example.com'] } }] }));
});
test('fragmented unicode SSE text completes exactly once', async () => {
  const events = [];
  const out = await translate(await stream([{ choices: [{ delta: { content: '你好' }, finish_reason: null }] }, { choices: [{ delta: {}, finish_reason: 'stop' }], usage: { prompt_tokens: 5, completion_tokens: 2, total_tokens: 7 } }]), 'model', e => events.push(e));
  assert.equal(out.output[0].content[0].text, '你好');
  assert.equal(events.filter(e => e.type === 'response.completed').length, 1);
  assert.equal(out.usage.total_tokens, 7);
});
test('tool identity and arguments survive fragmented stream, and empty text creates no phantom item', async () => {
  const events = [];
  const out = await translate(await stream([
    { choices: [{ delta: { tool_calls: [{ index: 0, id: 'c1', function: { name: 'sum', arguments: '{"x":' } }] } }] },
    { choices: [{ delta: { tool_calls: [{ index: 0, function: { arguments: '3}' } }] }, finish_reason: 'tool_calls' }] },
  ]), 'model', e => events.push(e));
  assert.equal(out.output.length, 1); assert.equal(out.output[0].call_id, 'c1');
  assert.equal(out.output[0].arguments, '{"x":3}');
  assert.equal(events.find(e => e.type === 'response.output_item.added').output_index, 0);
});
test('disconnect, SSE error, malformed data and missing finish never emit completion or executable tools', async () => {
  const tool = { choices: [{ delta: { tool_calls: [{ index: 0, id: 'c', function: { name: 'send', arguments: '{}' } }] } }] };
  for (const [chunks, suffix] of [[[tool], ''], [[tool], 'data: [DONE]\n\n'], [[tool, { error: { message: '503' } }], ''], [[], 'data: {broken}\n\n']]) {
    const events = [];
    await assert.rejects(() => stream(chunks, suffix).then(s => translate(s, 'model', e => events.push(e))));
    assert.ok(!events.some(e => e.type === 'response.completed' || e.type === 'response.output_item.done'));
  }
});
test('token limit marks incomplete and discards incomplete tool calls', async () => {
  const events = [];
  const out = await translate(await stream([{ choices: [{ delta: { tool_calls: [{ index: 0, id: 'c', function: { name: 'send', arguments: '{' } }] }, finish_reason: 'length' }] }]), 'model', e => events.push(e));
  assert.equal(out.status, 'incomplete'); assert.deepEqual(out.output, []);
  assert.ok(!events.some(e => e.type === 'response.completed'));
});
test('custom tools round trip without shell execution in the proxy', async () => {
  const { custom, chat } = toChat({ tools: [{ type: 'custom', name: 'apply_patch' }], input: 'hi' });
  assert.deepEqual(chat.tools[0].function.parameters.required, ['input']);
  const result = await translate(await stream([{ choices: [{ delta: { tool_calls: [{ index: 0, id: 'c', function: { name: 'apply_patch', arguments: '{"input":"patch"}' } }] }, finish_reason: 'tool_calls' }] }]), 'm', () => {}, custom);
  assert.equal(result.output[0].type, 'custom_tool_call'); assert.equal(result.output[0].input, 'patch');
});
test('same tool name in two namespaces stays distinct on calls and history replay', async () => {
  const tools = ['a', 'b'].map(name => ({ type: 'namespace', name, tools: [{ type: 'function', name: 'lookup' }] }));
  const converted = toChat({ tools, input: 'hi' });
  assert.notEqual(converted.chat.tools[0].function.name, converted.chat.tools[1].function.name);
  const result = await translate(await stream([{ choices: [{ delta: { tool_calls: [{ index: 0, id: 'c', function: { name: 'b__lookup', arguments: '{}' } }] }, finish_reason: 'tool_calls' }] }]), 'm', () => {}, converted.custom, converted.names);
  assert.equal(result.output[0].namespace, 'b'); assert.equal(result.output[0].name, 'lookup');
  const replay = toChat({ tools, input: result.output });
  assert.equal(replay.chat.messages[0].tool_calls[0].function.name, 'b__lookup');
});
