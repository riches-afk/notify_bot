from collections.abc import Callable, Coroutine, Mapping
from datetime import datetime, timedelta, tzinfo
from typing import Final, Literal, Self

EVENT_JOB_ERROR: Final[int]
EVENT_JOB_EXECUTED: Final[int]
EVENT_JOB_MAX_INSTANCES: Final[int]
EVENT_JOB_MISSED: Final[int]
EVENT_JOB_SUBMITTED: Final[int]
EVENT_SCHEDULER_SHUTDOWN: Final[int]

class SchedulerEvent:
    code: int
    alias: str | None
    def __init__(self, code: int, alias: str | None = ...) -> None: ...

class JobSubmissionEvent(SchedulerEvent):
    job_id: str
    jobstore: str
    scheduled_run_times: list[datetime]
    def __init__(
        self, code: int, job_id: str, jobstore: str, scheduled_run_times: list[datetime],
    ) -> None: ...

class JobExecutionEvent(SchedulerEvent):
    job_id: str
    jobstore: str
    scheduled_run_time: datetime
    retval: None
    exception: BaseException | None
    traceback: str | None
    def __init__(
        self, code: int, job_id: str, jobstore: str, scheduled_run_time: datetime,
        retval: None = ..., exception: BaseException | None = ..., traceback: str | None = ...,
    ) -> None: ...

class MemoryJobStore:
    def __init__(self) -> None: ...

class AsyncIOExecutor:
    def __init__(self) -> None: ...

class IntervalTrigger:
    interval: timedelta
    jitter: int | None

class Job:
    id: str
    name: str
    max_instances: int
    coalesce: bool
    misfire_grace_time: int | None
    next_run_time: datetime | None
    trigger: IntervalTrigger
    func: Callable[[], Coroutine[None, None, None]]
    def modify(self, *, next_run_time: datetime | None) -> Self: ...

class AsyncIOScheduler:
    def __init__(
        self, *, jobstores: Mapping[str, MemoryJobStore] = ...,
        executors: Mapping[str, AsyncIOExecutor] = ..., timezone: tzinfo = ...,
    ) -> None: ...
    @property
    def running(self) -> bool: ...
    def add_job(
        self, func: Callable[[], Coroutine[None, None, None]], trigger: Literal["interval"], *,
        seconds: int, id: str, name: str, max_instances: int, coalesce: bool,
        misfire_grace_time: int,
    ) -> Job: ...
    def start(self, paused: bool = ...) -> None: ...
    def pause(self) -> None: ...
    def shutdown(self, wait: bool = ...) -> None: ...
    def add_listener(
        self, callback: Callable[[SchedulerEvent], None], mask: int = ...,
    ) -> None: ...
    def remove_listener(self, callback: Callable[[SchedulerEvent], None]) -> None: ...
