import asyncio
import os
import signal
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest import IsolatedAsyncioTestCase, TestCase

from tests.manual.cli_process import ChildLimits, python_child, relay_command
from tests.manual.entry_point_fixture import source_entry_point
from tests.manual.loopback_config import loopback_configuration
from tests.manual.loopback_http import https_feed
from tests.manual.loopback_payloads import EventPlan
from tests.manual.loopback_ws import websocket_feed
from tests.manual.receipt_ledger import receipt_ledger
from tests.manual.receipt_sink import receipt_sink

ROOT = Path(__file__).resolve().parents[2]
RELAY_PATH = Path(os.environ.get("PHASE7_RELAY_PATH", str(ROOT / "src"))).resolve()
SIGNAL_CHILD = """import os, signal, sys
from types import FrameType
fd = int(os.environ['BARRIER_FD'])
memory = bytearray(4 * 1024 * 1024)
def received(number: int, frame: FrameType | None) -> None:
    os.write(fd, b'T' if number == signal.SIGTERM else b'I')
    if number == signal.SIGINT:
        sys.exit(0)
signal.signal(signal.SIGTERM, received)
signal.signal(signal.SIGINT, received)
os.write(fd, b'R')
while True:
    signal.pause()
"""


@contextmanager
def barrier() -> Iterator[tuple[socket.socket, socket.socket]]:
    parent, peer = socket.socketpair()
    with parent, peer:
        parent.setblocking(False)
        yield parent, peer


def fd_count() -> int:
    return len(tuple(Path("/proc/self/fd").iterdir()))


class CommandTests(TestCase):
    def test_selects_fixed_cli_arguments_when_config_path_contains_spaces(self) -> None:
        """Given a spaced config path; When composing argv; Then keep one unquoted path argument."""
        config = Path("fixture space/config.yaml")

        command = relay_command(config)

        self.assertEqual(command, ("-m", "relay_engine", "run", "-c", str(config)))


class ChildProcessTests(IsolatedAsyncioTestCase):
    async def test_spools_output_when_child_emits_more_than_tail_budget(self) -> None:
        """Given verbose real Python; When it exits; Then spool on disk and retain bounded tails."""
        with TemporaryDirectory() as directory:
            code = ("import os,sys; assert os.getcwd()==os.environ['EXPECTED_CWD']; "
                    "sys.stdout.write('x'*1048576+'OUT'); sys.stderr.write('y'*1048576+'ERR')")
            async with python_child(
                ("-c", code), cwd=Path(directory), environment={"EXPECTED_CWD": directory},
                limits=ChildLimits(tail_bytes=64),
            ) as child:
                exit_code = await child.wait()
                output = child.tail()

                self.assertEqual(exit_code, 0)
                self.assertGreater(child.stdout_path.stat().st_size, 1048576)
                self.assertEqual(output.stdout, b"x" * 61 + b"OUT")
                self.assertEqual(output.stderr, b"y" * 61 + b"ERR")
            self.assertEqual(child.tail(), output)
            self.assertFalse(child.stdout_path.exists())

    async def test_measures_owned_pid_when_repeated_signals_drain_child(self) -> None:
        """Given a pipe-ready child; When TERM repeats then INT; Then reap and retain PID RSS."""
        with TemporaryDirectory() as directory, barrier() as (parent, peer):
            async with python_child(
                ("-c", SIGNAL_CHILD), cwd=Path(directory),
                environment={"BARRIER_FD": str(peer.fileno())}, pass_fds=(peer.fileno(),),
            ) as child, asyncio.timeout(5):
                self.assertEqual(await asyncio.get_running_loop().sock_recv(parent, 1), b"R")
                first = child.rss.record_drained("first")
                for _ in range(2):
                    child.send_signal(signal.SIGTERM)
                    self.assertEqual(await asyncio.get_running_loop().sock_recv(parent, 1), b"T")
                final = child.rss.record_drained("final")

                child.send_signal(signal.SIGINT)
                self.assertEqual(await child.wait(), 0)

                self.assertGreater(first.rss_bytes, 4 * 1024 * 1024)
                self.assertEqual((first.pid, final.pid), (child.pid, child.pid))
                self.assertEqual((child.rss.first_drained, child.rss.final_drained), (first, final))
                self.assertGreaterEqual(child.rss.peak_bytes, final.rss_bytes)
                self.assertGreater(final.elapsed_seconds, first.elapsed_seconds)
            self.assertFalse(child.forced_kill)
            self.assertFalse(child.unexpected_exit)

    async def test_records_unexpected_code_when_child_exits_before_signal(self) -> None:
        """Given a failing Python child; When waiting; Then expose its unexpected exit and tail."""
        with TemporaryDirectory() as directory:
            async with python_child(
                ("-c", "import sys; print('failure', file=sys.stderr); sys.exit(7)"),
                cwd=Path(directory), environment={},
            ) as child:
                result = await child.wait()

                self.assertEqual(result, 7)
                self.assertTrue(child.unexpected_exit)
                self.assertEqual(child.tail().stderr, b"failure\n")
                with self.assertRaises(AssertionError):
                    child.ensure_running()

    async def test_reaps_owned_child_when_body_raises_and_term_is_ignored(self) -> None:
        """Given a TERM-resistant child; When the body fails; Then force-kill only after grace."""
        before_fds = fd_count()
        with TemporaryDirectory() as directory, barrier() as (parent, peer):
            with self.assertRaisesRegex(RuntimeError, "body"):
                async with python_child(
                    ("-c", SIGNAL_CHILD), cwd=Path(directory),
                    environment={"BARRIER_FD": str(peer.fileno())}, pass_fds=(peer.fileno(),),
                    limits=ChildLimits(shutdown_seconds=0.05),
                ) as child:
                    await asyncio.get_running_loop().sock_recv(parent, 1)
                    cleanup_started = monotonic()
                    raise RuntimeError("body")

            self.assertEqual(child.returncode, -signal.SIGKILL)
            self.assertTrue(child.forced_kill)
            self.assertGreaterEqual(monotonic() - cleanup_started, 0.05)
        self.assertEqual(fd_count(), before_fds)

    async def test_enforces_deadline_when_caller_only_waits_for_exit(self) -> None:
        """Given a blocked real child; When its deadline expires; Then mark timeout and reap."""
        with TemporaryDirectory() as directory:
            async with python_child(
                ("-c", "import signal; signal.pause()"), cwd=Path(directory), environment={},
                limits=ChildLimits(deadline_seconds=0.1, shutdown_seconds=0.1),
            ) as child:
                await child.wait()

                self.assertTrue(child.deadline_expired)
                self.assertEqual(child.returncode, -signal.SIGTERM)
                self.assertFalse(child.forced_kill)

    async def test_drains_cleanup_when_owner_is_cancelled_repeatedly(self) -> None:
        """Given TERM acknowledged but ignored; When cancelling twice; Then finish physical reap."""
        before = asyncio.all_tasks()
        with TemporaryDirectory() as directory, barrier() as (parent, peer):
            children = []

            async def own() -> None:
                async with python_child(
                    ("-c", SIGNAL_CHILD), cwd=Path(directory),
                    environment={"BARRIER_FD": str(peer.fileno())}, pass_fds=(peer.fileno(),),
                    limits=ChildLimits(shutdown_seconds=0.1),
                ) as child:
                    children.append(child)
                    await asyncio.Event().wait()

            async with asyncio.timeout(5):
                owner = asyncio.create_task(own())
                await asyncio.get_running_loop().sock_recv(parent, 1)
                owner.cancel()
                self.assertEqual(await asyncio.get_running_loop().sock_recv(parent, 1), b"T")
                owner.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await owner

            self.assertEqual(children[0].returncode, -signal.SIGKILL)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_closes_spool_when_process_creation_fails(self) -> None:
        """Given an absent working directory; When spawning; Then release owned file handles."""
        before = fd_count()
        with TemporaryDirectory() as directory, self.assertRaises(FileNotFoundError):
            async with python_child(
                ("-c", ""), cwd=Path(directory) / "missing", environment={},
            ):
                self.fail("spawn must fail")

        self.assertEqual(fd_count(), before)

    async def test_rejects_import_origins_when_child_root_is_not_selected_package(self) -> None:
        """Given real relay imports; When auditing the wrong root; Then fail the child audit."""
        with source_entry_point() as entry:
            code = """import relay_engine
from pathlib import Path
from tests.manual.process_rss import audit_relay_origins
audit_relay_origins(Path.cwd() / 'not-the-package')
"""
            async with python_child(
                ("-c", code), cwd=entry.path, environment=entry.environment(RELAY_PATH),
            ) as child:
                result = await child.wait()

                self.assertNotEqual(result, 0)
                self.assertIn(b"relay module outside selected import root", child.tail().stderr)


class LoopbackConfigurationTests(IsolatedAsyncioTestCase):
    async def test_parses_real_snapshot_when_child_discovers_fixture_metadata(self) -> None:
        """Given listeners/metadata; When parsing in a child; Then canonical fanout is valid."""
        with source_entry_point() as entry, https_feed(EventPlan(total=1)) as http:
            async with websocket_feed(EventPlan(total=1)) as ws:
                with (
                    receipt_ledger() as ledger, receipt_sink(ledger, "first") as first,
                    receipt_sink(ledger, "second") as second,
                    loopback_configuration(http, ws, (first, second)) as config,
                ):
                    environment = config.environment(entry, RELAY_PATH)
                    self.assertEqual(set(environment), {
                        "PATH", "PYTHONPATH", "PYTHONUNBUFFERED", "PYTHONNOUSERSITE",
                        "PHASE7_RELAY_PATH", "LOOPBACK_HTTP_CA", "SSL_CERT_FILE",
                        "PHASE7_FIRST_URL", "PHASE7_SECOND_URL",
                    })
                    environment["CONFIG"] = str(config.path)
                    code = """import os
from hashlib import sha256
from pathlib import Path
from relay_engine.infrastructure.config import load_configuration
from relay_engine.infrastructure.registry import builtin_registry
from tests.manual.process_rss import audit_relay_origins
registry = builtin_registry()
registry.discover()
parsed = load_configuration(Path(os.environ['CONFIG']), registry)
assert parsed.snapshot.config_hash == sha256(parsed.snapshot.rules_json.encode()).hexdigest()
assert [(s.id, s.plugin, s.interval_seconds) for s in parsed.config.sources] == [
    ('feed', 'loopback_http', 1), ('stream', 'ws_json', 1)]
assert parsed.config.sources[0].options['next_checkpoint_path'] == 'next'
assert parsed.config.engine.max_event_bytes == 1024
assert parsed.config.engine.max_batch_events == 100
assert parsed.config.engine.shutdown_grace_seconds == 3
assert (parsed.config.workers.backlog_soft_limit, parsed.config.workers.backlog_hard_limit
        ) == (50000, 60000)
assert parsed.config.routes[0].target_ids == ('first', 'second')
assert parsed.config.routes[0].processors[0].options['template'] == '{receipt}'
assert os.environ['PHASE7_FIRST_URL'].startswith('json://127.0.0.1:')
assert os.environ['PHASE7_SECOND_URL'] != os.environ['PHASE7_FIRST_URL']
origins = audit_relay_origins(Path(os.environ['PHASE7_RELAY_PATH']))
assert len(origins) > 10
print('canonical-config-and-origins-ok')
"""

                    async with python_child(
                        ("-c", code), cwd=entry.path, environment=environment,
                    ) as child:
                        self.assertEqual(await child.wait(), 0, child.tail())
                        self.assertEqual(child.tail().stdout, b"canonical-config-and-origins-ok\n")
                    self.assertFalse(config.database.exists())
                    self.assertNotIn(first.url, config.path.read_text())
                    self.assertEqual((http.request_count, ws.producer.connections), (0, 0))
                self.assertFalse(config.path.exists())
