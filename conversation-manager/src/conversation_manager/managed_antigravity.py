"""Prepare a vendor ACP process for the shared Antigravity environment."""
import asyncio

from .agents import AgentEnvironments
from .models import ConversationError, PreparedLaunch


async def prepare(agent, cwd, settings):
    from agent_manager import Error

    environments = AgentEnvironments(**agent['source'])
    try:
        descriptor = await asyncio.to_thread(environments.prepare_native, agent['environment_id'])
    except Error as error:
        raise ConversationError('environment', str(error)) from error
    if descriptor['target']['registry'] != agent['registry']:
        raise ConversationError('conflict', 'The original Antigravity environment changed')
    return PreparedLaunch(backend_id='antigravity', adapter_id='antigravity-acp', protocol='antigravity-acp',
                          argv=[], cwd=cwd, settings=settings,
                          transport={'kind': 'acp-stdio', 'agent_environment_ref': descriptor})
