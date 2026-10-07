// Stateless Responses compatibility for the reviewed opencode-proxy chat route.
// No tool is executed here. Unknown input and broken streams fail closed.
import { randomUUID, createHash } from 'node:crypto';

export class ProtocolError extends Error {}
const fail = message => { throw new ProtocolError(message); };
const text = value => typeof value === 'string' ? value : JSON.stringify(value ?? '');
const alias = (name, namespace) => {
  if (!namespace) return name;
  const value = `${namespace}__${name}`;
  return value.length <= 64 ? value : value.slice(0, 47) + '_' + createHash('sha256').update(value).digest('hex').slice(0, 16);
};

function content(parts) {
  if (typeof parts === 'string') return parts;
  if (!Array.isArray(parts)) fail('Unsupported message content');
  return parts.map(p => {
    if (['input_text', 'output_text', 'text'].includes(p.type)) return { type: 'text', text: p.text || '' };
    if (p.type === 'input_image' && typeof p.image_url === 'string')
      return { type: 'image_url', image_url: { url: p.image_url, ...(p.detail ? { detail: p.detail } : {}) } };
    return fail(`Unsupported content type: ${p.type}`);
  });
}

export function toChat(body) {
  if (body.previous_response_id || body.conversation || body.background)
    fail('This endpoint is stateless; send the complete input history');
  const custom = new Set();
  const names = new Map();
  const builtinSearch = (body.tools || []).some(t => t.type === 'web_search' || t.type === 'web_search_preview');
  // opencode-proxy executes its own network search loop. Keep search available
  // without advertising OpenAI's provider-hosted tool to a chat-only model.
  const definitions = (body.tools || []).flatMap(t => {
    if (['web_search', 'web_search_preview'].includes(t.type)) {
      if (t.filters || t.user_location || t.external_web_access === false) fail('Constrained web search is not supported by this proxy');
      return [];
    }
    return t.type === 'namespace' ? (t.tools || []).map(child => ({ ...child, namespace: t.name })) : [t];
  });
  const tools = definitions.map(t => {
    const name = alias(t.name, t.namespace);
    if (names.has(name)) fail('Duplicate tool alias');
    names.set(name, { name: t.name, ...(t.namespace ? { namespace: t.namespace } : {}) });
    if (t.type === 'custom') {
      custom.add(name);
      return { type: 'function', function: { name, description: t.description || '',
        parameters: { type: 'object', properties: { input: { type: 'string' } }, required: ['input'], additionalProperties: false } } };
    }
    if (t.type !== 'function') return fail(`Unsupported tool type: ${t.type}`);
    return { type: 'function', function: { name, description: t.description || '', parameters: t.parameters || { type: 'object', properties: {} } } };
  });
  const messages = [];
  if (body.instructions) messages.push({ role: 'system', content: body.instructions });
  const input = typeof body.input === 'string' ? [{ role: 'user', content: body.input }] : body.input;
  if (!Array.isArray(input)) fail('input must be a string or array');
  for (const item of input) {
    if (item.type === 'reasoning') continue; // Provider-specific opaque state cannot cross providers.
    if (['function_call', 'custom_tool_call'].includes(item.type)) {
      if (!item.call_id || !item.name) fail('Tool call is missing its identity');
      const call = { id: item.call_id, type: 'function', function: { name: alias(item.name, item.namespace),
        arguments: item.type === 'custom_tool_call' ? JSON.stringify({ input: item.input }) : text(item.arguments) } };
      const previous = messages.at(-1);
      if (previous?.role === 'assistant') (previous.tool_calls ||= []).push(call);
      else messages.push({ role: 'assistant', content: '', tool_calls: [call] });
    } else if (['function_call_output', 'custom_tool_call_output'].includes(item.type)) {
      if (!item.call_id) fail('Tool output is missing call_id');
      if (Array.isArray(item.output)) {
        const parts = content(item.output);
        messages.push({ role: 'tool', tool_call_id: item.call_id, content: parts.filter(p => p.type === 'text').map(p => p.text).join('\n') || 'See attached tool image.' });
        const images = parts.filter(p => p.type === 'image_url');
        if (images.length) messages.push({ role: 'user', content: [{ type: 'text', text: `Images returned by tool call ${item.call_id}:` }, ...images] });
      } else messages.push({ role: 'tool', tool_call_id: item.call_id, content: text(item.output) });
    } else if ((!item.type || item.type === 'message') && ['user', 'assistant', 'system', 'developer'].includes(item.role)) {
      messages.push({ role: item.role === 'developer' ? 'system' : item.role, content: content(item.content) });
    } else fail(`Unsupported input type: ${item.type}`);
  }
  const model = builtinSearch && !body.model.endsWith('-search') ? body.model + '-search' : body.model;
  const chat = { model, messages, tools, stream: true, stream_options: { include_usage: true } };
  for (const field of ['temperature', 'top_p', 'parallel_tool_calls']) if (body[field] !== undefined) chat[field] = body[field];
  if (body.max_output_tokens !== undefined) chat.max_tokens = body.max_output_tokens;
  if (body.reasoning?.effort) chat.reasoning_effort = body.reasoning.effort;
  if (body.tool_choice) chat.tool_choice = body.tool_choice.type === 'function'
    ? { type: 'function', function: { name: alias(body.tool_choice.name, body.tool_choice.namespace) } } : body.tool_choice;
  return { chat, custom, names };
}

export async function* sseObjects(readable) {
  const decoder = new TextDecoder();
  let buffer = '', data = [];
  for await (const bytes of readable) {
    buffer += decoder.decode(bytes, { stream: true });
    let pos;
    while ((pos = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, pos).replace(/\r$/, '');
      buffer = buffer.slice(pos + 1);
      if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
      if (!line && data.length) {
        const payload = data.join('\n'); data = [];
        if (payload === '[DONE]') yield { done: true };
        else { try { yield JSON.parse(payload); } catch { fail('Malformed upstream SSE'); } }
      }
    }
  }
  if (buffer.trim() || data.length) fail('Truncated upstream SSE');
}

export async function translate(readable, model, emit, custom = new Set(), names = new Map()) {
  let sequence = 0, finish = null, done = false, usage = null;
  const output = [], calls = new Map();
  let message = null;
  const response = { id: `resp_${randomUUID()}`, object: 'response', created_at: Math.floor(Date.now() / 1000), model, status: 'in_progress', output: [] };
  const send = event => emit({ ...event, sequence_number: sequence++ });
  await send({ type: 'response.created', response: { ...response } });
  for await (const chunk of sseObjects(readable)) {
    if (chunk.error) fail(`Upstream stream error: ${text(chunk.error.message || chunk.error).slice(0, 300)}`);
    if (chunk.done) { done = true; continue; }
    if (chunk.usage) usage = chunk.usage;
    const choice = chunk.choices?.[0];
    if (!choice) continue;
    if (choice.finish_reason) finish = choice.finish_reason;
    const delta = choice.delta || {};
    if (delta.content) {
      if (!message) {
        message = { type: 'message', id: `msg_${randomUUID()}`, role: 'assistant', status: 'in_progress', content: [{ type: 'output_text', text: '', annotations: [] }] };
        output.push(message);
        await send({ type: 'response.output_item.added', output_index: output.indexOf(message), item: { ...message, content: [] } });
        await send({ type: 'response.content_part.added', output_index: output.indexOf(message), item_id: message.id, content_index: 0, part: { ...message.content[0] } });
      }
      message.content[0].text += delta.content;
      await send({ type: 'response.output_text.delta', output_index: output.indexOf(message), item_id: message.id, content_index: 0, delta: delta.content });
    }
    for (const part of delta.tool_calls || []) {
      const index = part.index ?? 0;
      const call = calls.get(index) || { id: '', name: '', arguments: '' };
      if (part.id) call.id = part.id;
      if (part.function?.name) call.name += part.function.name;
      if (part.function?.arguments) call.arguments += part.function.arguments;
      calls.set(index, call);
    }
  }
  if (!done || !finish) fail('Upstream stream ended without a terminal marker');
  if (!['stop', 'tool_calls', 'length', 'content_filter'].includes(finish)) fail(`Unsupported finish reason: ${finish}`);
  const completed = ['stop', 'tool_calls'].includes(finish);
  if (completed && !message && !calls.size) fail('Empty upstream completion');
  // Never expose executable tool calls until the entire upstream turn is valid.
  if (completed) for (const call of calls.values()) {
    if (!call.id || !call.name) fail('Incomplete upstream tool identity');
    let args;
    try { args = JSON.parse(call.arguments); } catch { fail('Incomplete upstream tool arguments'); }
    const isCustom = custom.has(call.name);
    if (isCustom && typeof args.input !== 'string') fail('Invalid custom tool input');
    output.push({ type: isCustom ? 'custom_tool_call' : 'function_call', id: `fc_${randomUUID()}`, call_id: call.id, ...(names.get(call.name) || { name: call.name }),
      ...(isCustom ? { input: args.input } : { arguments: call.arguments }), status: 'completed' });
  }
  for (const [index, item] of output.entries()) {
    if (item === message) {
      item.status = completed ? 'completed' : 'incomplete';
      await send({ type: 'response.output_text.done', output_index: index, item_id: item.id, content_index: 0, text: item.content[0].text });
      await send({ type: 'response.content_part.done', output_index: index, item_id: item.id, content_index: 0, part: item.content[0] });
    } else {
      const key = item.type === 'custom_tool_call' ? 'input' : 'arguments';
      const eventPrefix = item.type === 'custom_tool_call' ? 'response.custom_tool_call_input' : 'response.function_call_arguments';
      await send({ type: 'response.output_item.added', output_index: index, item: { ...item, [key]: '', status: 'in_progress' } });
      await send({ type: `${eventPrefix}.delta`, output_index: index, item_id: item.id, delta: item[key] });
      await send({ type: `${eventPrefix}.done`, output_index: index, item_id: item.id, name: item.name, [key]: item[key] });
    }
    await send({ type: 'response.output_item.done', output_index: index, item });
  }
  Object.assign(response, { output, status: completed ? 'completed' : 'incomplete',
    usage: usage ? { input_tokens: usage.prompt_tokens || 0, output_tokens: usage.completion_tokens || 0, total_tokens: usage.total_tokens || 0,
      input_tokens_details: { cached_tokens: usage.prompt_tokens_details?.cached_tokens || 0 }, output_tokens_details: { reasoning_tokens: usage.completion_tokens_details?.reasoning_tokens || 0 } } : null,
    ...(completed ? {} : { incomplete_details: { reason: finish === 'length' ? 'max_output_tokens' : 'content_filter' } }) });
  await send({ type: completed ? 'response.completed' : 'response.incomplete', response });
  return response;
}
