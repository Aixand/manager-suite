"""Live CLI reopening targets the original profile and native writer."""
import os
import sys
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

from agent_manager.errors import Error
from agent_manager.interfaces.cli.continuation import continue_session
from agent_manager.runtime.native import codex_live
from agent_manager.runtime.runs import finish_run
from tests.test_codex_native_admission import NativeFixture


@unittest.skipUnless(sys.platform == 'linux', 'Native live Codex requires Linux')
class LiveCodexTests(NativeFixture, unittest.TestCase):
    def register(self, *, server_pid=None):
        run_id = uuid.uuid4().hex
        state = self.manager.state()
        profile = self.manager.resolve_profile('main')
        row = dict(agent='main', environment_id=profile.environment_id, profile_id=profile.profile_id,
                   runtime=codex_live.RUNTIME, home=str(self.home), pid=os.getpid(),
                   server_pid=server_pid or os.getpid(), status='running',
                   socket=str(self.base / 'app.sock'), program=str(self.program))
        state['runs'][run_id] = row
        self.manager.save(state)
        return run_id, row

    def test_checks_exact_writer_and_original_profile_before_probing(self):
        import fcntl
        self.manager.new_profile('other')
        self.register()
        with (self.locks / (self.sid + '.lock')).open('w') as writer:
            fcntl.flock(writer, fcntl.LOCK_EX)
            with patch.object(codex_live, 'loaded', new_callable=AsyncMock) as loaded:
                loaded.return_value = [self.sid]
                self.assertIsNone(codex_live.find_live(self.manager, self.saved, 'other'))
                loaded.assert_not_called()
                record = codex_live.find_live(self.manager, self.saved, 'main')
                self.assertEqual(record['server_pid'], os.getpid())
                loaded.assert_awaited_once_with(record['socket'])
                loaded.return_value = []
                self.assertIsNone(codex_live.find_live(self.manager, self.saved))
            with patch.object(codex_live, 'loaded', new_callable=AsyncMock) as loaded, patch.object(
                    codex_live, 'writer_pid', return_value=os.getpid() + 1):
                self.assertIsNone(codex_live.find_live(self.manager, self.saved))
                loaded.assert_not_called()

    def test_continue_offers_live_action_without_starting_another_execution(self):
        _, record = self.register()
        picker = Mock(side_effect=[0, 0, 0, None])
        with patch.object(codex_live, 'find_live', return_value=record), patch.object(
                codex_live, 'attach', return_value=0) as attach, patch.object(
                self.manager, '_run_native') as launch, patch(
                'agent_manager.interfaces.cli.continuation.Path.cwd', return_value=self.base):
            self.assertEqual(continue_session(self.manager, picker=picker), 0)
            self.assertEqual(picker.call_args_list[0].args[0], 'Choose a native session')
            self.assertEqual(picker.call_args.args[2][0][0], 'Open live session')
            self.assertEqual(attach.call_args.args[1]['native_id'], self.sid)
            launch.assert_not_called()
            attach.reset_mock()
            self.assertEqual(continue_session(self.manager, picker=picker), 0)
            attach.assert_not_called()
            launch.assert_not_called()

    def test_open_rejects_a_different_profile(self):
        self.manager.new_profile('other')
        with patch.object(codex_live, 'attach') as attach, self.assertRaisesRegex(Error, 'original profile'):
            codex_live.open_session(self.manager, self.sid, 'other')
        attach.assert_not_called()

    def test_stop_requests_the_worker_and_preserves_retained_history(self):
        run_id, _ = self.register()
        with self.assertRaisesRegex(Error, 'has not confirmed'):
            codex_live.stop_run(self.manager, run_id, timeout=0)
        self.assertTrue(self.manager.state()['runs'][run_id]['stop_requested'])
        finish_run(self.manager, run_id, status='finished')
        self.assertEqual(codex_live.stop_run(self.manager, run_id, timeout=0)['status'], 'already_closed')
        self.assertIn(self.saved['ref'], self.manager.state()['sessions'])
