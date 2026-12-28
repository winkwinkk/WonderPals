import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from backend.runtime.session import (SessionStore, SessionConflict, SessionNotFound,
                                     StepInProgress, EngineSessionAdapter)
from tests.runtime.helpers import snapshot


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.store = SessionStore()
        self.original = snapshot()
        self.sid = self.store.create(self.original)

    def test_isolation_and_defensive_copies(self):
        other = self.store.create(snapshot("run2"))
        self.original.messages.append({"text": "outside"})
        current, rev = self.store.read(self.sid)
        self.assertEqual(current.messages, [])
        current.messages.append({"text": "inside"})
        self.assertEqual(self.store.read(self.sid)[0].messages, [])
        self.store.save(self.sid, current, expected_revision=rev)
        current.messages[0]["text"] = "mutated"
        self.assertEqual(self.store.read(self.sid)[0].messages[0]["text"], "inside")
        self.assertEqual(self.store.read(other)[0].messages, [])

    def test_stopped_snapshot_cannot_be_overwritten_by_late_result(self):
        late, rev = self.store.read(self.sid)
        stopped, _ = self.store.read(self.sid)
        stopped.control_decision.status = "STOPPED"
        stopped.state.progress.stopped = True
        self.store.save(self.sid, stopped, expected_revision=rev)
        with self.assertRaises(SessionConflict):
            self.store.save(self.sid, late, expected_revision=rev)
        self.assertEqual(self.store.read(self.sid)[0].control_decision.status, "STOPPED")

    def test_old_version_rejected_even_with_current_revision(self):
        old, rev = self.store.read(self.sid)
        newer = old.model_copy(deep=True)
        newer.state.version = newer.control_decision.version = 2
        rev = self.store.save(self.sid, newer, expected_revision=rev)
        with self.assertRaises(SessionConflict):
            self.store.save(self.sid, old, expected_revision=rev)

    def test_identity_and_version_consistency(self):
        current, rev = self.store.read(self.sid)
        current.run_id = "other"
        with self.assertRaises(SessionConflict):
            self.store.save(self.sid, current, expected_revision=rev)
        current, rev = self.store.read(self.sid)
        current.state.task_id = "other"
        with self.assertRaises(SessionConflict):
            self.store.save(self.sid, current, expected_revision=rev)
        current.state.version = 2
        with self.assertRaises(ValueError):
            self.store.save(self.sid, current, expected_revision=rev)

    def test_lookup_duplicates_policy_and_cursor(self):
        self.assertEqual(self.store.session_id_for_run("run1"), self.sid)
        with self.assertRaises(SessionConflict):
            self.store.create(snapshot())
        with self.assertRaises(SessionConflict):
            self.store.create(snapshot("run2"), session_id=self.sid)
        with self.assertRaises(ValueError):
            self.store.create(snapshot("run2"), policy="invalid")
        self.store.advance_turn(self.sid, expected_revision=0)
        self.assertEqual(self.store.metadata(self.sid), {"policy": "dynamic", "turn_index": 1})
        with self.assertRaises(SessionConflict):
            self.store.advance_turn(self.sid, expected_revision=0)
        other = self.store.create(snapshot("run2"), policy="round_robin")
        self.assertEqual(self.store.metadata(other)["turn_index"], 0)
        with self.assertRaises(SessionNotFound):
            self.store.read("missing")
        with self.assertRaises(SessionNotFound):
            self.store.session_id_for_run("missing")

    def test_concurrent_steps_rejected_but_other_sessions_allowed(self):
        entered, release = Event(), Event()
        other = self.store.create(snapshot("run2"))

        def hold_step():
            with self.store.step_guard(self.sid):
                entered.set()
                self.assertTrue(release.wait(5))

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(hold_step)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(StepInProgress):
                    with self.store.step_guard(self.sid):
                        self.fail("duplicate entered")
                with self.store.step_guard(other):
                    pass
            finally:
                release.set()
            future.result()
        with self.assertRaises(RuntimeError):
            with self.store.step_guard(self.sid):
                raise RuntimeError("step failed")
        with self.store.step_guard(self.sid):
            pass

    def test_engine_adapter_and_concurrent_revision_conflict(self):
        adapter = EngineSessionAdapter(self.store)
        with self.assertRaises(SessionConflict):
            adapter.save(snapshot())
        old = adapter.load("run1")
        self.assertEqual(adapter.session_id("run1"), self.sid)

        def update():
            newer = adapter.load("run1")
            newer.control_decision.status = "STOPPED"
            adapter.save(newer)

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(update).result()
        with self.assertRaises(SessionConflict):
            adapter.save(old)
        current = adapter.load("run1")
        adapter.save(current)
        adapter.save(current)
        self.assertEqual(adapter.load("run1").control_decision.status, "STOPPED")
