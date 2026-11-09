import sys
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Literal, assert_never


@dataclass(frozen=True, slots=True)
class RssSample:
    pid: int
    elapsed_seconds: float
    rss_bytes: int
    hwm_bytes: int


class PidRss:
    """Keep only this child's kernel high-water mark and two caller-confirmed drained samples."""

    def __init__(self, pid: int, started: float) -> None:
        self.pid = pid
        self.started = started
        self.peak_bytes = 0
        self.samples_taken = 0
        self.first_drained: RssSample | None = None
        self.final_drained: RssSample | None = None

    def sample(self) -> RssSample | None:
        try:
            with Path(f"/proc/{self.pid}/status").open(encoding="ascii") as status:
                fields = dict(line.split(":", 1) for line in status.read(16384).splitlines())
        except FileNotFoundError:
            return None
        if "VmRSS" not in fields or "VmHWM" not in fields:
            return None
        sample = RssSample(
            self.pid, monotonic() - self.started,
            int(fields["VmRSS"].split()[0]) * 1024,
            int(fields["VmHWM"].split()[0]) * 1024,
        )
        self.samples_taken += 1
        self.peak_bytes = max(self.peak_bytes, sample.rss_bytes, sample.hwm_bytes)
        return sample

    def record_drained(self, stage: Literal["first", "final"]) -> RssSample:
        """Call only after durable engine success/backlog checks, never just sink arrivals."""
        sample = self.sample()
        if sample is None:
            raise AssertionError("owned child has no live RSS sample")
        match stage:
            case "first":
                if self.first_drained is not None:
                    raise AssertionError("first drained sample already recorded")
                self.first_drained = sample
            case "final":
                if self.first_drained is None or self.final_drained is not None:
                    raise AssertionError("final drained sample requires one earlier first sample")
                self.final_drained = sample
            case unreachable:
                assert_never(unreachable)
        return sample


@dataclass(frozen=True, slots=True)
class ModuleOrigin:
    name: str
    path: Path


def audit_relay_origins(expected_root: Path) -> tuple[ModuleOrigin, ...]:
    """Execute inside the audited child after imports; this cannot inspect a different process."""
    expected = expected_root.resolve()
    origins = []
    for name, module in tuple(sys.modules.items()):
        if name == "relay_engine" or name.startswith("relay_engine."):
            origin = None if module is None else module.__file__
            if origin is None or not Path(origin).resolve().is_relative_to(expected):
                raise AssertionError(f"relay module outside selected import root: {name}")
            origins.append(ModuleOrigin(name, Path(origin).resolve()))
    if not origins:
        raise AssertionError("no imported relay modules to audit")
    return tuple(sorted(origins, key=lambda origin: origin.name))
