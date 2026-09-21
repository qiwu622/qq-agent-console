"""Fixed worker entry point. Job secrets arrive via systemd LoadCredential.

The worker has a fresh private /tmp and a dynamic UID. Neither CLI loads user
configuration, plugins or host project instructions. QQ capabilities come only
from the existing task-scoped MCP service, which rechecks sender permissions.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def command(job, directory):
    profile = job['profile']
    env = {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'SSL_CERT_FILE', 'SSL_CERT_DIR')}
    env.update(HOME=str(directory), TMPDIR=str(directory), NO_COLOR='1')
    mcp = dict(command=sys.executable, args=[job['mcp']], env={
        'QQ_CONTEXT_SOCKET': job.get('contextSocket', '/run/qq-context/context.sock'),
        'QQ_CONTEXT_BOUND_TOKEN': job['contextToken'],
        'QQ_CONTEXT_ALLOW_IMAGES': '1' if job.get('supportsImages') else '0',
    })
    if profile['harnessId'] == 'claude-code':
        env.update(ANTHROPIC_API_KEY=job['apiKey'], ANTHROPIC_BASE_URL=job['baseUrl'],
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', CLAUDE_CODE_SIMPLE='1',
                   CLAUDE_CONFIG_DIR=str(directory / 'claude'))
        config = directory / 'mcp.json'
        config.write_text(json.dumps({'mcpServers': {'qq_context': mcp}}))
        return [job['claude'], '--bare', '--setting-sources', '', '--tools', '',
                '--strict-mcp-config', '--mcp-config', str(config), '--allowedTools', 'mcp__qq_context__request',
                '--permission-mode', 'dontAsk', '--disable-slash-commands', '--no-session-persistence',
                '--output-format', 'stream-json', '--verbose', '--model', profile['modelId'],
                '--effort', profile.get('reasoningEffort') or 'high', '-p'], env
    env.update(DEEPSEEK_API_KEY=job['apiKey'], DEEPSEEK_BASE_URL=job['baseUrl'],
               DSH_HOME=str(directory / 'dsh'), DSH_TELEMETRY_DISABLED='1',
               QQ_DSH_ROOT=str(Path(job['dsh']).parent.parent),
               QQ_JOB_FILE=str(directory / 'job.json'))
    # An explicit provider catalog is required for native MCP image projection.
    # Never infer vision support from a model name.
    disabled = ['tool-bash', 'tool-pwsh', 'tool-jobs', 'tool-fs', 'tool-fs-search',
                'tool-skill', 'tool-subagent-control', 'tool-subagent-list-agents',
                'tool-subagent', 'tool-subagent-fork', 'tool-subagent-report', 'tool-workflow',
                'tool-goal', 'tool-ralph', 'tool-str-replace-editor', 'tool-web',
                'agent-instructions', 'skill-filesystem', 'session-title-llm']
    patch = [{'id': item, 'disabled': True} for item in disabled]
    patch += [dict(id='tools',config=dict(mode='native'))]
    patch += [dict(id='agent-default-model', config=dict(provider='deepseek-official', model=profile['modelId'])),
              dict(id='llm-deepseek', config=dict(apiKeyEnv='DEEPSEEK_API_KEY', baseURL=job['baseUrl'],
                   thinking='enabled' if profile.get('enableReasoning', True) else 'disabled',
                   reasoningEffort=profile.get('reasoningEffort') or 'high', maxTokens=8192,
                   models=[dict(id=profile['modelId'], contextWindow=131072, maxTokens=8192,
                                inputModalities=['text', 'image'] if job.get('supportsImages') else ['text'])])),
              # Cordis patch `name` is a match guard, not a replacement field.
              dict(id='headless-runner', disabled=True),
              {'insert': [dict(id='qq-headless-runner', name=str(Path(__file__).with_name('dsh_driver.mjs')),
                              inject=['headlessStartup'], config={}),
                         dict(id='qq-mcp', name='@deepseek-ai/dsh-mcp-client', config=dict(
                  serverName='qq_context', transport='stdio', failOnStartupError=True,
                  toolCallTimeoutMs=125000, **mcp))]}]
    config = directory / 'qq.patch.yml'
    config.write_text(json.dumps(patch))  # JSON is a YAML subset; no interpolation.
    (directory / 'job.json').write_text(json.dumps({'prompt': job['prompt']}))
    return [job['node'], job['dsh'], '--profile', 'headless', '--patch', str(config), 'QQ task'], env


def main():
    credential = Path(os.environ['CREDENTIALS_DIRECTORY']) / 'job'
    job = json.loads(credential.read_text())
    with tempfile.TemporaryDirectory(prefix='qq-harness-') as temp:
        directory = Path(temp)
        args, env = command(job, directory)
        child = subprocess.Popen(args, cwd=directory, env=env, stdin=subprocess.PIPE,
                                 stdout=sys.stdout, stderr=sys.stderr, text=True)
        child.communicate(job['prompt'] if job['profile']['harnessId'] == 'claude-code' else '')
        raise SystemExit(child.returncode)


if __name__ == '__main__':
    main()
