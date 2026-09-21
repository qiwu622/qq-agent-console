// Adapter against @deepseek-ai/dsh 0.1.0-rc.8 public Agent/Session APIs.
// Emits only execution metadata and terminal output, never tool arguments.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import { randomUUID } from 'node:crypto';
const require = createRequire(path.join(process.env.QQ_DSH_ROOT, 'package.json'));
const load = name => import(pathToFileURL(require.resolve(name)).href);
const { installModelSelection } = await load('@deepseek-ai/dsh-agent');
const { createUserMessage } = await load('@deepseek-ai/dsh-llm');
const { SessionId } = await load('@deepseek-ai/dsh-session');
export const name = 'qq-headless-runner';
export const inject = ['agentDefaultModel', 'agents', 'sessions'];
const emit = value => process.stdout.write(JSON.stringify(value) + '\n');
export function apply(ctx) {
  emit({ type: 'qq_progress', event: 'driver_initialized' });
  const exit = ctx.get('appExit');
  async function run() {
    await ctx.get('loader')?.await();
    emit({ type: 'qq_progress', event: 'plugins_ready' });
    if (!ctx.get('tools')?.get('mcp__qq_context__request')) throw new Error('QQ MCP unavailable');
    const selection = ctx.get('agentDefaultModel').currentSelection();
    const id = `qq-${randomUUID()}`;
    const { agent } = await ctx.get('agents').create({
      sessionId: SessionId(id), meta: { cwd: process.cwd() },
      agentOptions: { provider: selection.provider, model: selection.model },
      setup: child => { installModelSelection(child, { current: selection, assembled: undefined }); },
    });
    await agent.whenIdle();
    const baseline = agent.session.seq;
    let cursor = baseline;
    const progress = () => {
      for (const event of agent.session.events) {
        if (event.seq <= cursor) continue;
        cursor = event.seq;
        emit({ type: 'qq_progress', event: event.type, seq: cursor });
      }
    };
    const timer = setInterval(progress, 500);
    try {
      const { prompt } = JSON.parse(fs.readFileSync(process.env.QQ_JOB_FILE, 'utf8'));
      agent.followup(createUserMessage({ content: [{ type: 'text', text: prompt }], source: { kind: 'user' } }));
      await agent.whenIdle();
      await ctx.get('sessions').flush(agent.session);
      progress();
      const events = agent.session.events.filter(event => event.seq > baseline);
      const end = events.filter(event => event.type === 'turn/end').at(-1);
      const message = events.filter(event => event.type === 'assistant/message').at(-1);
      const result = message?.data.message.content.filter(x => x.type === 'text').map(x => x.text).join('') || '';
      const ok = end?.data.reason?.kind === 'completed';
      emit({ type: 'result', subtype: ok ? 'success' : 'error', is_error: !ok,
             result, session_id: id, model: selection.model,
             error: ok ? undefined : 'DSH turn did not complete' });
      exit(ok ? 0 : 1);
    } finally { clearInterval(timer); }
  }
  run().catch(error => {
    process.stderr.write(`DSH driver: ${String(error?.message || error).slice(0, 1000)}\n`);
    process.stderr.write(String(error?.stack || '').split('\n').filter(line => /^\s+at /.test(line)).slice(0, 8).join('\n') + '\n');
    emit({ type: 'result', subtype: 'error', is_error: true, error: 'DSH driver failed' }); exit(1);
  });
}
