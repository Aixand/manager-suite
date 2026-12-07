"""Bounded Agent Client Protocol v1 JSON-RPC over a child process' stdio."""
import asyncio
import json
from contextlib import suppress

from .models import ConversationError
from .stdio import MessageTooLarge

MAX_MESSAGE_BYTES = 4 * 1024 * 1024


class AcpConnection:
    def __init__(self, transport, update, request, disconnected):
        self.transport = transport
        self.update, self.handle_request = update, request
        self.disconnected = disconnected
        self.closing = False
        self.next_id = 0
        self.pending = {}
        self.handlers = set()
        self.reader = asyncio.create_task(self.read())

    async def send(self, **payload):
        try:
            await self.transport.send(json.dumps({'jsonrpc': '2.0', **payload}, allow_nan=False))
        except MessageTooLarge as error:
            raise ConversationError('validation', 'Antigravity ACP message exceeds the transport limit') from error
        except (OSError, ConnectionError, ValueError) as error:
            raise ConversationError('transport', 'Antigravity ACP delivery is unconfirmed', uncertain=True) from error

    async def request(self, method, params, *, timeout=15):
        if self.reader.done():
            raise ConversationError('transport', 'Antigravity ACP disconnected')
        self.next_id += 1
        identity = self.next_id
        result = self.pending[identity] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(timeout):
                await self.send(id=identity, method=method, params=params)
                return await result
        except TimeoutError as error:
            raise ConversationError('transport', 'Antigravity ACP did not confirm the operation', uncertain=True) from error
        finally:
            self.pending.pop(identity, None)
            if not result.done():
                result.cancel()
            elif not result.cancelled():
                result.exception()

    async def reply(self, row):
        if row['method'] != 'session/request_permission':
            await self.send(id=row['id'], error={'code': -32601, 'message': 'Client method unavailable'})
            return
        result, observe = await self.handle_request(row['id'], row.get('params') or {})
        try:
            await self.send(id=row['id'], result=result)
        except ConversationError as error:
            if observe is not None:
                observe(error)
            raise
        if observe is not None:
            observe(None)

    def handler_done(self, task):
        self.handlers.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self.reader.cancel()

    async def read(self):
        try:
            async for raw in self.transport:
                row = json.loads(raw)
                if not isinstance(row, dict) or row.get('jsonrpc') != '2.0':
                    raise ValueError('Invalid ACP message')
                if 'method' in row:
                    if 'id' not in row:
                        if row['method'] == 'session/update':
                            self.update(row.get('params') or {})
                        continue
                    if len(self.handlers) >= 32:
                        raise ValueError('Too many outstanding ACP client requests')
                    task = asyncio.create_task(self.reply(row))
                    self.handlers.add(task)
                    task.add_done_callback(self.handler_done)
                    continue
                result = self.pending.get(row.get('id'))
                if result is None or result.done():
                    continue
                if 'error' in row:
                    detail = row['error']
                    if detail.get('code') == -32000 and 'authentication required' in str(detail.get('message', '')).casefold():
                        result.set_exception(ConversationError('authentication', 'Sign in to Antigravity on the workspace host'))
                    else:
                        result.set_exception(ConversationError('provider_rejected', 'Antigravity rejected the ACP request'))
                elif isinstance(row.get('result'), dict):
                    result.set_result(row['result'])
                else:
                    raise ValueError('Invalid ACP response')
        finally:
            for result in self.pending.values():
                if not result.done():
                    result.set_exception(ConversationError('transport', 'Antigravity ACP disconnected', uncertain=True))
            for task in self.handlers:
                task.cancel()
            if not self.closing:
                self.disconnected('Antigravity ACP disconnected')

    async def close(self):
        self.closing = True
        with suppress(OSError):
            await self.transport.close()
        tasks = [self.reader, *self.handlers]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
