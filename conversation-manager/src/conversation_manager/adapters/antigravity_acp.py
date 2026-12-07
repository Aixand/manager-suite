"""A retained conversation over the official Antigravity CLI's ACP v1 server."""
import asyncio

from ..acp import AcpConnection, MAX_MESSAGE_BYTES
from ..codex_runtime import NativeRuntime
from ..models import ConversationError
from ..provider_policy import compatibility
from ..turn_output import TurnOutput


class AntigravityAcpAdapter:
    protocol_version = 'acp/1'
    reply_mode = 'sdk_callback'

    def __init__(self, core, prepared):
        self.core, self.prepared = core, prepared
        self.runtime = NativeRuntime()
        self.wire = None
        self.session_id = None
        self.output = None
        self.model = None
        self.mode = None
        self.cancelled = asyncio.Event()
        self.approvals = set()
        self.tool_calls = {}
        self.raw = {}

    async def start(self):
        transport = await self.runtime.start(self.prepared.transport['agent_environment_ref'], self.prepared.cwd,
            ['acp', '--stdio', '--disable-telemetry', '--sandbox'], provider='antigravity', label='Antigravity',
            max_message_bytes=MAX_MESSAGE_BYTES)
        self.wire = AcpConnection(transport, self.update, self.permission, self.core.transport_lost)
        hello = await self.wire.request('initialize', {'protocolVersion': 1, 'clientCapabilities': {},
                                                       'clientInfo': self.prepared.client_info})
        if hello.get('protocolVersion') != 1:
            raise ConversationError('unsupported', 'The installed CLI does not support ACP v1')
        agent = hello.get('agentInfo') or {}
        self.adapter_version = agent.get('version')
        checked = compatibility('antigravity', self.adapter_version, backend='antigravity-acp')
        if not checked['compatible']:
            raise ConversationError('unsupported', checked['reason'])
        await self.wire.request('session/list', {})
        self.raw = {'agent': 'Antigravity', 'authentication': 'provider-managed-login', 'access': {'permission_modes': ['ask']}}
        supported = {'create_session', 'load_session', 'send', 'events', 'cancel', 'permissions', 'history',
                     'close_session', 'session_state', 'turn_result', 'set_config', 'set_model'}
        self.operations = {name: {'supported': name in supported, 'scope': 'session',
            'reason': None if name in supported else 'Unavailable for Antigravity ACP',
            'evidence': {'cli': self.adapter_version, 'protocol': self.protocol_version}}
            for name in self.core.operation_names}

    def validate_settings(self, settings):
        if set(settings) - {'cwd', 'model', 'access'} or settings.get('access') not in (None, {'permission_mode': 'ask'}):
            raise ConversationError('unsupported', 'Antigravity Chat uses native resources and interactive tool approvals')
        if 'model' in settings and (not isinstance(settings['model'], str) or not settings['model'].strip()):
            raise ConversationError('validation', 'Select a valid Antigravity model')

    async def create(self, settings):
        if self.session_id is not None:
            raise ConversationError('conflict', 'This worker already owns an Antigravity session')
        result = await self.wire.request('session/new', {'cwd': settings['cwd'], 'mcpServers': []})
        self.session_id = result.get('sessionId')
        if not isinstance(self.session_id, str) or not self.session_id:
            raise ConversationError('uncertain', 'Antigravity did not confirm the session identity', uncertain=True)
        self.update_model(result)
        try:
            if self.mode and self.mode.get('currentValue') not in ('', 'default'):
                await self.set_provider_option(self.mode, 'default')
                if not self.mode or self.mode.get('currentValue') != 'default':
                    raise ConversationError('configuration', 'Antigravity did not confirm interactive approval mode')
            if settings.get('model') and (self.model or {}).get('currentValue') != settings['model']:
                await self.set_model(settings['model'])
        except ConversationError as error:
            raise ConversationError(error.code, error.message, uncertain=True,
                                    recovery={'native_session_id': self.session_id}) from error
        return self.session_id, {'identity_evidence': 'observed'}

    def validate_send(self, session):
        if self.wire.reader.done() or self.session_id != session['native_session_id']:
            raise ConversationError('runtime_stopped', 'The Antigravity session is no longer connected')
        if self.mode and self.mode.get('currentValue') not in ('', 'default'):
            raise ConversationError('configuration', 'The Antigravity session changed its interactive approval mode')

    async def load(self, session, settings):
        self.validate_send(session)
        return {'session_id': self.session_id}

    def validate_content(self, session, content):
        if any(row.get('type') != 'text' for row in content):
            raise ConversationError('unsupported', 'Antigravity Chat currently accepts text messages')

    async def prompt(self, session, content, turn):
        self.validate_send(session)
        self.output, self.cancelled = TurnOutput(), asyncio.Event()
        self.tool_calls.clear()
        self.core.emit('message.delta', {'role': 'user', 'text': '\n'.join(row['text'] for row in content)}, self.session_id)
        try:
            response = await self.wire.request('session/prompt', {'sessionId': self.session_id,
                'prompt': [{'type': 'text', 'text': row['text']} for row in content]}, timeout=3600)
            reason = response.get('stopReason')
            if reason not in ('end_turn', 'max_tokens', 'max_turn_requests', 'refusal', 'cancelled'):
                raise ConversationError('uncertain', 'Antigravity did not report a recognized turn outcome', uncertain=True)
            for request_id in self.approvals:
                self.core.response_observed(request_id)
            return {**self.output.result(), 'status': 'cancelled' if reason == 'cancelled' else 'completed', 'stop_reason': reason}
        except ConversationError as error:
            for request_id in self.approvals:
                self.core.response_observed(request_id, error.to_dict())
            raise
        finally:
            self.output = None
            self.approvals.clear()

    async def cancel(self, session, turn):
        self.validate_send(session)
        self.cancelled.set()
        await self.wire.send(method='session/cancel', params={'sessionId': self.session_id})

    async def permission(self, identity, params):
        cancelled = {'outcome': {'outcome': 'cancelled'}}
        if self.output is None or params.get('sessionId') != self.session_id or self.cancelled.is_set():
            return cancelled, None
        choices = [dict(optionId=row['optionId'], kind=row['kind'], name=row.get('name') or row['kind'])
                   for row in params.get('options', []) if row.get('kind') in ('allow_once', 'reject_once')
                   and isinstance(row.get('optionId'), str)]
        if not any(row['kind'] == 'allow_once' for row in choices):
            return cancelled, None
        tool = params.get('toolCall') or {}
        request_id = f'{self.session_id}:{self.wire.next_id}:{identity}'
        answer = asyncio.create_task(self.core.request(self.session_id, 'permission', 'session/request_permission',
            request_id, choices=choices, native={'params': {'message': tool.get('title') or 'Allow this Antigravity tool?',
                'tool': tool.get('title') or 'Antigravity', 'arguments': tool.get('rawInput') or {}}}))
        stop = asyncio.create_task(self.cancelled.wait())
        try:
            await asyncio.wait((answer, stop), return_when=asyncio.FIRST_COMPLETED)
            if answer.cancelled() or not answer.done():
                return cancelled, None
            selection = answer.result()
        finally:
            for task in (answer, stop):
                if not task.done():
                    task.cancel()
            await asyncio.gather(answer, stop, return_exceptions=True)

        def observe(error):
            if error is None:
                self.core.response_submitted(request_id)
                self.approvals.add(request_id)
            else:
                self.core.response_observed(request_id, error.to_dict())

        if self.cancelled.is_set() and selection['outcome'] == 'selected':
            rejected = ConversationError('conflict', 'The turn was cancelled before the approval was sent')
            return cancelled, lambda error: observe(error or rejected)
        if selection['outcome'] == 'selected':
            return {'outcome': {'outcome': 'selected', 'optionId': selection['option_id']}}, observe
        return cancelled, observe

    def update(self, params):
        if params.get('sessionId') != self.session_id:
            return
        update = params.get('update') or {}
        kind = update.get('sessionUpdate')
        if kind == 'config_option_update':
            self.update_model(update)
            return
        if self.output is None:
            return
        if kind in ('agent_message_chunk', 'agent_thought_chunk'):
            content = update.get('content') or {}
            if content.get('type') == 'text' and isinstance(content.get('text'), str):
                text = content['text']
                role = 'assistant' if kind == 'agent_message_chunk' else 'reasoning'
                if role == 'assistant':
                    self.output.append(text)
                self.core.emit('message.delta', {'role': role, 'text': text}, self.session_id)
        elif kind in ('tool_call', 'tool_call_update'):
            identity = update.get('toolCallId')
            if not isinstance(identity, str):
                return
            current = self.tool_calls.get(identity, {})
            current = {**current, **{k: update[k] for k in ('title', 'status', 'rawInput') if k in update}}
            self.tool_calls[identity] = current
            self.output.tool()
            self.core.emit('tool.result' if current.get('status') in ('completed', 'failed') else 'tool.start',
                {'tool_call_id': identity, 'name': current.get('title') or 'Antigravity tool',
                 'status': current.get('status', 'pending'), 'arguments': current.get('rawInput')}, self.session_id)

    def update_model(self, result):
        if 'configOptions' not in result:
            return
        self.model = self.mode = None
        for option in result['configOptions']:
            if option.get('category') == 'model' and option.get('type') == 'select':
                choices = []
                for row in option.get('options', []):
                    choices.extend(row.get('options', []) if 'group' in row else [row])
                self.model = {**option, 'options': choices}
            elif option.get('category') == 'mode' and option.get('type') == 'select':
                self.mode = option

    async def configuration(self, session):
        return {'options': [{**self.model, 'id': 'model'}] if self.model else []}

    def validate_config(self, session, config_id, value):
        if config_id != 'model' or not self.model or not any(row.get('value') == value for row in self.model['options']):
            raise ConversationError('validation', 'Choose a model advertised by Antigravity for this session')

    async def set_model(self, value):
        self.validate_config(None, 'model', value)
        await self.set_provider_option(self.model, value)
        if not self.model or self.model.get('currentValue') != value:
            raise ConversationError('configuration', 'Antigravity did not confirm the selected model', uncertain=True)

    async def set_provider_option(self, option, value):
        result = await self.wire.request('session/set_config_option', {'sessionId': self.session_id,
            'configId': option['id'], 'value': value})
        self.update_model(result)

    async def optional(self, method, session, params):
        if method in ('set_config', 'set_model'):
            self.validate_config(session, params.get('config_id', 'model'), params.get('value', params.get('model')))
            await self.set_model(params.get('value', params.get('model')))
            result = await self.configuration(session)
            self.core.emit('session.config', result, self.session_id)
            return result
        if method == 'history':
            return self.core.store.history_page(session)
        if method == 'close_session':
            await self.close()
            return {'closed': True}
        raise ConversationError('unsupported', 'This Antigravity ACP operation is unavailable')

    async def close(self):
        if self.wire is not None:
            await self.wire.close()
        await self.runtime.close()
