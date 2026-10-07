import http from 'node:http';
import { once } from 'node:events';
import { toChat, translate, ProtocolError } from './responses.mjs';

const upstream = process.env.UPSTREAM_URL || 'http://127.0.0.1:8789';
let active = 0;
const json = (res, status, body) => { res.writeHead(status, { 'content-type': 'application/json' }); res.end(JSON.stringify(body)); };
http.createServer(async (req, res) => {
  if (req.method === 'GET' && req.url === '/health') return json(res, 200, { ok: true, active, compatibility: 'responses-v1' });
  if (req.method !== 'POST' || req.url !== '/v1/responses') return json(res, 404, { error: { message: 'Unsupported endpoint' } });
  if (active >= 4) return json(res, 429, { error: { message: 'Model gateway is busy; retry later' } });
  active++;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 300000);
  res.on('close', () => controller.abort());
  try {
    const chunks = []; let size = 0;
    for await (const chunk of req) {
      size += chunk.length;
      if (size > 48 * 1024 * 1024) throw new ProtocolError('Request too large');
      chunks.push(chunk);
    }
    const body = JSON.parse(Buffer.concat(chunks));
    const { chat, custom, names } = toChat(body);
    const up = await fetch(upstream + '/v1/chat/completions', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(chat), signal: controller.signal });
    if (!up.ok) {
      const error = await up.text();
      res.writeHead(up.status, { 'content-type': 'application/json' });
      return res.end(error);
    }
    if (!up.headers.get('content-type')?.includes('text/event-stream')) throw new Error('Upstream did not return an event stream');
    if (body.stream === false) {
      const result = await translate(up.body, body.model, async () => {}, custom, names);
      return json(res, 200, result);
    }
    res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-cache', 'x-accel-buffering': 'no' });
    res.flushHeaders();
    await translate(up.body, body.model, async event => {
      if (!res.write(`event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`)) await once(res, 'drain', { signal: controller.signal });
    }, custom, names);
    res.end();
  } catch (err) {
    const message = err instanceof ProtocolError || err instanceof SyntaxError ? err.message : 'Model stream failed or timed out';
    // Metadata only: no prompts, images, authentication, or tool arguments in logs.
    console.error(JSON.stringify({ event: 'request_failed', type: err.name, reason: message }));
    if (!res.headersSent) json(res, err instanceof ProtocolError || err instanceof SyntaxError ? 400 : 502, { error: { message } });
    else if (!res.destroyed) res.end(`event: error\ndata: ${JSON.stringify({ type: 'error', code: 'upstream_stream_error', message })}\n\n`);
  } finally { clearTimeout(timer); controller.abort(); active--; }
}).listen(Number(process.env.PORT || 8790), '127.0.0.1');
