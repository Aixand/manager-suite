"""Prepare the API-key route for managed Claude Agent SDK conversations."""
import asyncio
import os

from .agents import AgentEnvironments
from .models import ConversationError, PreparedLaunch
from .support import claude_sdk_support


def credential_reference(identifier):
    if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 128:
        raise ConversationError('authentication', 'Select an Anthropic API credential for this Claude conversation')
    return dict(provider='claude', method='api-key', id=identifier)


async def launch_inputs(agent, reference, resolve_credential):
    if not callable(resolve_credential):
        raise ConversationError('authentication', 'Configure an Anthropic API key for this Claude conversation')
    checked = claude_sdk_support()
    if not checked['compatible']:
        raise ConversationError('installation', checked['reason'])
    environments = AgentEnvironments(**agent['source'])
    target = await asyncio.to_thread(environments.resolve, agent['environment_id'])
    if target['registry'] != agent['registry']:
        raise ConversationError('conflict', 'The original Agent Manager registry changed')
    executable = environments.claude_executable()
    key = resolve_credential(reference['id'])
    if not isinstance(key, str) or not key.strip() or any(c in key for c in '\0\r\n'):
        raise ConversationError('authentication', 'Configure an Anthropic API key for this Claude conversation')
    return dict(AIXAND_CLAUDE_CLI=executable, ANTHROPIC_API_KEY=key,
                PATH=os.environ.get('PATH', os.defpath),
                CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST='1',
                CLAUDE_CODE_SUBPROCESS_ENV_SCRUB='1',
                CLAUDE_CODE_RESUME_INTERRUPTED_TURN='0')


async def prepare(agent, cwd, settings, credential_id, resolve_credential):
    reference = credential_reference(credential_id)
    env = await launch_inputs(agent, reference, resolve_credential)
    return PreparedLaunch(backend_id='claude', adapter_id='claude-sdk', protocol='claude-agent-sdk',
        argv=[], cwd=cwd, transport=dict(kind='sdk', agent_ref=agent),
        settings=settings, credential_refs=[reference], env=env)
