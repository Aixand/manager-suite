"""Worker-owned provider processes and public Agent Manager environment leases."""
import asyncio
from copy import deepcopy
import os
import subprocess
import sys

from .agents import AgentEnvironments
from .models import ConversationError


class NativeRuntime:
    def __init__(self):
        self.process = self.guard = None
        self._socket_listener = False

    async def start(self, descriptor, cwd, arguments, *, provider, label, max_message_bytes, endpoint=None):
        agents = AgentEnvironments(provider, config=descriptor['config'], root=descriptor['root'])
        self.guard = (agents.lease_codex if provider == 'codex' else agents.lease_native)(descriptor)
        try:
            lease = self.guard.__enter__()
        except Exception as exc:
            self.guard = None
            raise ConversationError('conflict', f'The {label} environment is unavailable or changed; prepare again') from exc
        if lease.descriptor != descriptor:
            # Aliases are display metadata; they may change between preparations.
            expected, observed = deepcopy(descriptor), deepcopy(lease.descriptor)
            expected['target'].pop('aliases', None)
            observed['target'].pop('aliases', None)
            if expected != observed:
                await self.close()
                raise ConversationError('conflict', f'The selected {label} environment changed')
        from .stdio import StdioTransport
        self._socket_listener = endpoint is not None
        command = [descriptor['executable'], *arguments]
        from aixand_local_runtime import process_start
        identity = process_start(os.getpid())
        if identity is None:
            await self.close()
            raise ConversationError('unsupported', 'Native process ownership could not be verified')
        command = [sys.executable, '-I', '-B', '-m', 'conversation_manager.native_process',
                   '--owner', str(os.getpid()), '--owner-start', identity, '--', *command]
        try:
            with lease.subprocess_options() as options:
                self.process = await asyncio.create_subprocess_exec(
                    *command, cwd=cwd, env=lease.env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL if endpoint else asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, limit=max_message_bytes + 1,
                    **options, **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
            return None if endpoint else StdioTransport(self.process, max_message_bytes=max_message_bytes)
        except BaseException:
            await self.close()
            raise

    async def close(self):
        if self.process is not None:
            self.process.stdin.close()
            if self._socket_listener and self.process.returncode is None:
                # A socket listener does not exit on stdin EOF. Signal its
                # verified process guard; it owns native descendant cleanup.
                try:
                    self.process.terminate()
                except ProcessLookupError:
                    pass
            # Drain output so a full pipe cannot hold process.wait() open.
            async def drain():
                try:
                    while self.process.stdout is not None and await self.process.stdout.read(65536):
                        pass
                except (OSError, ConnectionError):
                    pass
            output = asyncio.create_task(drain())
            try:
                # Let the owner finish job cleanup after the provider sees EOF.
                await asyncio.wait_for(self.process.wait(), 5)
            except asyncio.TimeoutError:
                try:
                    self.process.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(self.process.wait(), 5)
                except asyncio.TimeoutError:
                    try:
                        self.process.kill()
                    except ProcessLookupError:
                        pass
            await self.process.wait()
            await output
            self.process = None
        if self.guard is not None:
            self.guard.__exit__(None, None, None)
            self.guard = None


class CodexRuntime(NativeRuntime):
    async def start(self, descriptor, cwd, *, endpoint=None):
        from .native_codex import MAX_MESSAGE_BYTES

        return await super().start(descriptor, cwd, ['app-server', '--listen',
            'unix://' + endpoint if endpoint else 'stdio://'], provider='codex', label='Codex',
            max_message_bytes=MAX_MESSAGE_BYTES, endpoint=endpoint)
