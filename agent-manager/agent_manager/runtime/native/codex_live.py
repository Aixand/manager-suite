"""Own an attachable native Codex app-server for one managed CLI run."""
import argparse
import asyncio
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time

from agent_manager.errors import Error
from agent_manager.runtime.native.codex_continuation import _native_version, writer_pid
from agent_manager.runtime.native.codex_wire import CodexWireError, NativeCodexConnection
from agent_manager.runtime.runs import RunNotFoundError, finish_run, read_run, update_run
from agent_manager.storage.files import private_dir
from agent_manager.storage.locks import locks
from agent_manager.storage.platform import check_process


RUNTIME = 'codex-live'


def require_supported(manager):
    if manager.provider != 'codex' or sys.platform != 'linux':
        raise Error('Attachable native runs currently require Codex on Linux')
    if manager.config['runtime'] != 'direct':
        raise Error('Use the Undercurrent reattach command for runs using that runtime')


def launch(manager, run_id, arguments):
    from agent_manager.interfaces.cli.tui import require_terminal
    from agent_manager.runtime.native.launch import managed_codex_options
    require_terminal()
    require_supported(manager)
    if '--no-daemon' in managed_codex_options(arguments):
        raise Error('--attachable cannot be combined with native --no-daemon')
    program = str(_native_version(manager))
    record = read_run(manager, run_id)
    home, cwd = Path(record['home']), Path(record['cwd'])
    private_dir(home)
    variables = manager.launch_environment(home, cwd=cwd)
    private_dir(manager.root / 'sdk-runs')
    log = manager.root / 'sdk-runs' / (run_id + '.log')
    worker = [sys.executable, '-m', __name__, str(manager.root.parent), run_id]
    if manager.config_path:
        worker.extend(('--config', str(manager.config_path)))
    update_run(manager, run_id, runtime=RUNTIME, program=program, status='prepared', launcher_pid=os.getpid())
    try:
        with os.fdopen(os.open(log, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600), 'ab') as output:
            process = subprocess.Popen(worker, cwd=cwd, env=variables, stdin=subprocess.DEVNULL,
                                       stdout=output, stderr=output, start_new_session=True)
    except BaseException:
        finish_run(manager, run_id, status='failed', error='Could not start the live Codex worker')
        raise
    threading.Thread(target=process.wait, daemon=True).start()
    try:
        deadline = time.monotonic() + 15
        while True:
            record = read_run(manager, run_id)
            if record.get('status') == 'running':
                break
            if record.get('status') == 'failed' or process.poll() is not None:
                finish_run(manager, run_id, status='failed', error='Could not start the private Codex app-server')
                raise Error(f'Could not start the private Codex app-server. See {log}')
            if time.monotonic() >= deadline:
                mark(manager, run_id, stop_requested=True)
                raise Error(f'Timed out starting the private Codex app-server. See {log}')
            time.sleep(.05)
        print(f'Attachable Codex run: {run_id}\nStop: agent codex stop {run_id}', file=sys.stderr, flush=True)
        return subprocess.call([program, '--remote', 'unix://' + record['socket'], *arguments],
                               cwd=cwd, env=variables)
    finally:
        mark(manager, run_id, initial_terminal_closed=True)


def mark(manager, run_id, **changes):
    with locks(manager.lock_root, 'registry', wait=True):
        state = manager.state()
        record = state['runs'].get(run_id)
        if record is None or record.get('runtime') != RUNTIME:
            return False
        record.update(changes)
        manager.save(state)
        return True


async def loaded(socket):
    async with NativeCodexConnection(socket, timeout=2) as wire:
        return (await wire.request('thread/loaded/list'))['data']


def find_live(manager, saved, profile=None):
    """Resolve only the backend currently holding this exact conversation."""
    if manager.provider != 'codex' or sys.platform != 'linux':
        return None
    home = Path(saved['history_home'])
    target = manager.resolve_profile(profile) if profile is not None else None
    if target and (target.environment_id != saved['origin_environment_id']
                   or manager.home(target).resolve() != home):
        return None
    thread_id = saved['native_id']
    pid = writer_pid(home / 'thread-writer-locks' / (thread_id + '.lock'))
    if pid is None:
        return None
    candidates = [row for row in manager.state()['runs'].values()
                  if row.get('runtime') == RUNTIME and row.get('status') == 'running'
                  and not row.get('stop_requested') and row.get('server_pid') == pid
                  and row['environment_id'] == saved['origin_environment_id']
                  and row.get('home') == str(home)]
    if len(candidates) != 1:
        return None
    record = candidates[0]
    try:
        if thread_id in asyncio.run(loaded(record['socket'])):
            return record
    except (CodexWireError, OSError):
        pass
    return None


def attach(manager, saved, record):
    from agent_manager.interfaces.cli.tui import require_terminal
    require_terminal()
    home, cwd = Path(record['home']), Path(saved['cwd'])
    lock = home / 'thread-writer-locks' / (saved['native_id'] + '.lock')
    if writer_pid(lock) != record['server_pid']:
        raise Error('The live conversation ended while opening it. Use continue to resume its history.')
    return subprocess.call([record['program'], '--remote', 'unix://' + record['socket'],
                            'resume', saved['native_id']], cwd=cwd,
                           env=manager.launch_environment(home, cwd=cwd))


def open_session(manager, session, profile=None):
    if manager.provider != 'codex' or sys.platform != 'linux':
        raise Error('Opening an attachable native session currently requires Codex on Linux')
    from agent_manager.profiles.sessions import find
    saved = find(manager, session)
    if profile is not None and manager.resolve_profile(profile).environment_id != saved['origin_environment_id']:
        raise Error('Open live session requires the conversation’s original profile')
    record = find_live(manager, saved, profile)
    if record is None:
        raise Error('This conversation has no attachable Agent Manager backend. Use continue for saved history, or launch a new run with --attachable.')
    return attach(manager, saved, record)


def stop_run(manager, run_id, timeout):
    """Ask the worker that owns the backend to stop and reap its child."""
    if not re.fullmatch(r'[0-9a-f]{32}', run_id):
        return None
    try:
        record = read_run(manager, run_id)
    except RunNotFoundError:
        return None
    if record.get('runtime') != RUNTIME:
        return None
    result = dict(session=run_id, native_id=record.get('thread_id') or run_id, status='already_closed')
    if not mark(manager, run_id, stop_requested=True):
        return result
    deadline = time.monotonic() + timeout
    while run_id in manager.state()['runs']:
        if time.monotonic() >= deadline:
            raise Error('Codex has not confirmed the attachable run stopped')
        time.sleep(.05)
    return dict(result, status='stopped')


async def supervise(manager, run_id, socket):
    record = read_run(manager, run_id)
    stopping = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopping.set)
    args = [record['program'], 'app-server', '--listen', 'unix://' + socket]
    process = await asyncio.create_subprocess_exec(*args, cwd=record['cwd'])
    try:
        async with asyncio.timeout(10):
            while not Path(socket).is_socket() and process.returncode is None:
                await asyncio.sleep(.05)
        if process.returncode is not None:
            raise Error('Native Codex app-server exited during startup')
        async with NativeCodexConnection(socket, timeout=2) as wire:
            await wire.request('thread/loaded/list')
            update_run(manager, run_id, server_pid=process.pid, socket=socket, status='running')
            while process.returncode is None and not stopping.is_set():
                record = read_run(manager, run_id)
                if record.get('stop_requested'):
                    break
                detached = record.get('initial_terminal_closed')
                if not detached:
                    try:
                        check_process(record['launcher_pid'])
                    except ProcessLookupError:
                        detached = True
                    except PermissionError:
                        pass
                if detached:
                    try:
                        threads = (await wire.request('thread/loaded/list'))['data']
                    except CodexWireError:
                        # Leave a live backend available when the control probe loses contact.
                        threads = None
                    if threads == []:
                        break
                await asyncio.sleep(.5)
    finally:
        if process.returncode is None:
            try:
                process.terminate()
                await asyncio.wait_for(process.wait(), 3)
            except ProcessLookupError:
                pass
            except TimeoutError:
                process.kill()
                await process.wait()


def main():
    from agent_manager.manager import Manager
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root')
    parser.add_argument('run_id')
    parser.add_argument('--config')
    args = parser.parse_args()
    manager = Manager('codex', root=args.root, config=args.config)
    run_id = args.run_id
    with locks(manager.lock_root, 'codex-live-' + run_id):
        record = read_run(manager, run_id)
        if record.get('status') != 'prepared':
            return
        if record.get('stop_requested'):
            finish_run(manager, run_id, status='finished')
            return
        if not mark(manager, run_id, pid=os.getpid()):
            return
        status, error = 'finished', None
        try:
            with tempfile.TemporaryDirectory(prefix='am-codex-') as folder:
                asyncio.run(supervise(manager, run_id, str(Path(folder) / 'app.sock')))
        except (Error, OSError, TimeoutError) as failure:
            status, error = 'failed', 'Could not run the private Codex app-server'
            print(type(failure).__name__, file=sys.stderr)
        finally:
            finish_run(manager, run_id, status=status, error=error)


if __name__ == '__main__':
    main()
