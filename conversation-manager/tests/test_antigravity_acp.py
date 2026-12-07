"""Exercise the managed ACP route against a credential-free stdio fixture."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from conversation_manager import Client, ConversationError


AGENT = r'''
import json
import os
import sys

assert sys.argv[1:3] == ['acp', '--stdio']
assert 'GEMINI_API_KEY' not in os.environ
session = 'fixture-antigravity-session'
model = 'one'
prompt = None

def emit(**message):
    print(json.dumps({'jsonrpc': '2.0', **message}), flush=True)

def options():
    return [{'id': 'agent-model', 'category': 'model', 'type': 'select', 'name': 'Model',
             'currentValue': model, 'options': [{'value': 'one', 'name': 'One'}, {'value': 'two', 'name': 'Two'}]}]

def chunk(text):
    emit(method='session/update', params={'sessionId': session, 'update': {
        'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': text}}})

for line in sys.stdin:
    request = json.loads(line)
    method, identity = request.get('method'), request.get('id')
    params = request.get('params', {})
    if method == 'initialize':
        result = {'protocolVersion': 1, 'agentInfo': {'version': '1.5.25'}}
    elif method == 'session/list':
        result = {'sessions': []}
    elif method == 'session/new':
        result = {'sessionId': session, 'configOptions': options()}
    elif method == 'session/set_config_option':
        assert params['configId'] == 'agent-model'
        model = params['value']
        result = {'configOptions': options()}
    elif method == 'session/prompt':
        prompt = identity
        emit(id='approval', method='session/request_permission', params={'sessionId': session,
            'toolCall': {'toolCallId': 'tool', 'title': 'Fixture tool'}, 'options': [
                {'optionId': 'once', 'kind': 'allow_once'}, {'optionId': 'always', 'kind': 'allow_always'},
                {'optionId': 'deny', 'kind': 'reject_once'}]})
        continue
    elif method == 'session/cancel':
        continue
    elif identity == 'approval':
        outcome = request['result']['outcome']
        if outcome['outcome'] == 'cancelled':
            result = {'stopReason': 'cancelled'}
        else:
            chunk(outcome['optionId'])
            result = {'stopReason': 'end_turn'}
        identity = prompt
    else:
        raise AssertionError(request)
    emit(id=identity, result=result)
'''


@unittest.skipUnless(os.name == 'posix', 'Executable fixture uses a POSIX shebang')
class AntigravityAcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_retained_chat_settings_approvals_cancel_and_read_only_history(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='acp-fixture-')))
        self.enterContext(patch.dict(os.environ, HOME=str(root), GEMINI_API_KEY='fixture-ambient-key'))
        (root / '.gemini' / 'antigravity-cli').mkdir(parents=True)
        executable = root / 'agy'
        executable.write_text(f'#!{sys.executable}\n' + AGENT)
        executable.chmod(0o700)
        config = root / 'agents.toml'
        config.write_text(f'[providers.antigravity]\nexecutable={json.dumps(str(executable))}\n')
        client = Client(root / 'conversations', agent_config=config, agent_root=root / 'agents')
        agent, = await client.available_agents(providers=('antigravity',))
        chat = await client.start_conversation(agent=agent['reference'], cwd=root, operation_id='create')
        self.addAsyncCleanup(client.stop_startup, 'create', operation_id='stop')
        self.addAsyncCleanup(chat.disconnect)
        self.assertFalse((await chat.capabilities())['operations']['restore_session']['supported'])
        self.assertEqual((await chat.set_config('model', 'two', operation_id='model'))['status'], 'completed')
        self.assertEqual((await chat.configuration())['options'][0]['currentValue'], 'two')

        async def approval():
            async with asyncio.timeout(5):
                while not (requests := await chat.pending_requests()):
                    await asyncio.sleep(.02)
            return requests[0]

        async def complete(key):
            async with asyncio.timeout(5):
                while (row := await client.operation(key))['status'] in ('pending', 'accepted'):
                    await asyncio.sleep(.02)
            return row

        for option in ('once', 'deny'):
            sent = await chat.send('Show approval', operation_id='prompt-' + option)
            request = await approval()
            self.assertEqual([row['optionId'] for row in request['choices']], ['once', 'deny'])
            await chat.respond(request['request_id'], {'outcome': 'selected', 'option_id': option}, operation_id='answer-' + option)
            self.assertEqual((await complete('prompt-' + option))['status'], 'completed')
            self.assertEqual((await chat.turn_result(sent['result']['turn_id']))['final_text'], option)
            self.assertEqual((await complete('answer-' + option))['status'], 'completed')

        sent = await chat.send('Cancel while waiting', operation_id='prompt-cancel')
        await approval()
        await chat.cancel(sent['result']['turn_id'], operation_id='cancel')
        self.assertTrue((await complete('cancel'))['result']['cancellation_observed'])
        self.assertFalse(await chat.pending_requests())
        await client.stop_startup('create', operation_id='stop')
        self.assertTrue((await client.history(chat.reference))['entries'])
        with self.assertRaisesRegex(ConversationError, 'Automatic restore requires'):
            await client.resume_conversation(chat.reference, operation_id='restore')
