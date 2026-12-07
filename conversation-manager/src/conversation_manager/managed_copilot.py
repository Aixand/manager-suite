"""Bind managed SDK conversations to an Agent Manager Copilot environment."""
import asyncio
from contextlib import suppress

from .agents import AgentEnvironments
from .models import ConversationError, PreparedLaunch


async def release_rejected_worker(client, child, runtime, operation_id):
    """Release a worker and its profile lease after a definite startup rejection."""
    if child.get('status') == 'failed' and runtime:
        with suppress(ConversationError):
            await client.terminate_runtime(runtime, operation_id=operation_id)


async def prepare(agent, cwd, settings, *, original=None):
    from agent_manager import Error

    environments = AgentEnvironments(**agent['source'])
    try:
        descriptor = await asyncio.to_thread(environments.prepare_native, agent['environment_id'])
    except Error as error:
        raise ConversationError('environment', str(error)) from error
    target = descriptor['target']
    if (descriptor.get('provider') != 'copilot' or target['registry'] != agent['registry']
            or original is not None and target['home'] != original['target']['home']):
        raise ConversationError('conflict', 'The original Copilot environment changed')
    reference = dict(provider='copilot', method='copilot-login', id=agent['environment_id'])
    return PreparedLaunch(backend_id='copilot', adapter_id='copilot-sdk', protocol='copilot-sdk',
        argv=[], cwd=cwd, transport=dict(kind='sdk', agent_ref=agent, agent_environment_ref=descriptor),
        settings=settings, credential_refs=[reference])
