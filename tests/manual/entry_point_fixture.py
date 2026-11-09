import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory


@dataclass(frozen=True, slots=True)
class SourceEntryPoint:
    path: Path

    def environment(
        self, relay_path: Path, *, https_ca: Path | None = None, wss_ca: Path | None = None,
    ) -> dict[str, str]:
        root = Path(__file__).resolve().parents[2]
        environment = dict(os.environ)
        paths = self.path, root, relay_path.resolve()
        environment["PYTHONPATH"] = os.pathsep.join(map(str, paths))
        environment.pop("LOOPBACK_HTTP_CA", None)
        environment.pop("SSL_CERT_FILE", None)
        if https_ca is not None:
            environment["LOOPBACK_HTTP_CA"] = str(https_ca.resolve())
        if wss_ca is not None:
            environment["SSL_CERT_FILE"] = str(wss_ca.resolve())
        return environment


@contextmanager
def source_entry_point() -> Iterator[SourceEntryPoint]:
    with TemporaryDirectory(prefix="phase7-entry-point-") as directory:
        path = Path(directory)
        metadata = path / "relay_phase7_loopback_fixture-0.0.0.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: relay-phase7-loopback-fixture\nVersion: 0.0.0\n"
            "Summary: Temporary trusted TEST-ONLY Source discovery metadata\n",
            encoding="utf-8",
        )
        (metadata / "entry_points.txt").write_text(
            "[relay_engine.sources]\n"
            "loopback_http = tests.manual.source_plugin:factory\n",
            encoding="utf-8",
        )
        yield SourceEntryPoint(path)
