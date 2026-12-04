"""
Job service (spec §39–42).

`POST /searches` returns in milliseconds; the search itself runs here. Phase 2
runs jobs as asyncio tasks in the API process — which already gives the property
the spec cares about most (§41): one user's search never blocks another's,
because every job is independent and the stages are concurrent internally.

What in-process jobs do *not* give is horizontal scale or durability across a
restart. That is Phase 7: this class keeps its interface and `_spawn` becomes
`celery_app.send_task("run_search", ...)`.

A job that dies with its process is **never run again by itself**. Re-running a
search pays for its queries, pages and judgements a second time, so a job whose
heartbeat stopped is marked failed, its search says it was interrupted, and its
reservation is settled in full (`recover`). The user starts it again — and confirms
its price again — if they still want it.
"""

import asyncio
import contextlib
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.repository import Repository
from app.models.common import SearchStatus
from app.models.job import Job, JobKind, JobStatus
from app.models.search import Search
from app.services.search.pipeline import SearchPipeline
from app.services.spend.spend_service import SpendService
from app.workers.tasks import run_search

log = get_logger(__name__)

#: What an interrupted search says, on its own record and on its job's.
INTERRUPTED = (
    "Interrupted: the server stopped while this search was running. It was not "
    "run again automatically, so nothing was spent twice - start it again if needed."
)


class JobService:
    def __init__(
        self,
        repository: Repository,
        pipeline_factory: Callable[[], SearchPipeline],
        spend: SpendService,
        settings: Settings,
    ) -> None:
        self.repo = repository
        self.spend = spend
        self.settings = settings
        # A fresh pipeline per job: it carries per-run progress and usage.
        self._pipeline_factory = pipeline_factory
        self._tasks: dict[str, asyncio.Task[None]] = {}
        #: This process, as written on the jobs it runs.
        self.instance_id = f"inst_{uuid.uuid4().hex[:12]}"
        self._watcher: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Clean up after a crash, then keep this process's jobs visibly alive."""
        if self.settings.recover_interrupted_searches:
            await self.recover()
        self._watcher = asyncio.create_task(self._watch(), name="jobs:watch")

    async def enqueue_search(self, search: Search) -> Job:
        job = Job(
            id=f"job_{uuid.uuid4().hex[:12]}",
            kind=JobKind.RUN_SEARCH,
            status=JobStatus.QUEUED,
            search_id=search.id,
            user_id=search.user_id,
        )
        await self.repo.save_job(job)
        self._tasks[job.id] = asyncio.create_task(
            self._execute(job), name=f"run_search:{search.id}"
        )
        return job

    async def cancel_search(self, search_id: str) -> None:
        """
        The pipeline notices the cancelled status at its next checkpoint, so the
        stage it is in finishes cleanly instead of being torn down mid-write.
        """
        for job_id, task in list(self._tasks.items()):
            job = await self.repo.get_job(job_id)
            if job and job.search_id == search_id and not task.done():
                await self._finish(job, JobStatus.CANCELLED)

    async def shutdown(self) -> None:
        if self._watcher is not None:
            self._watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watcher
        pending = [task for task in self._tasks.values() if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    @property
    def running(self) -> int:
        return sum(1 for task in self._tasks.values() if not task.done())

    async def recover(self) -> int:
        """
        Close what a dead process left open, without running anything again.

        * a queued or running job silent for `job_stale_after_seconds` is failed,
          its search too, and the search's reservation is settled in full — what
          the run spent before it died was never fully measured;
        * a reservation still open for a search that is no longer running (the
          process died between finishing and settling) is settled in full as well.

        Jobs of other live processes keep their heartbeat fresh and are left alone.
        Returns how many jobs were recovered.
        """
        now = datetime.now(UTC)
        before = now - timedelta(seconds=self.settings.job_stale_after_seconds)
        recovered = 0
        for job in await self.repo.stale_jobs(before):
            task = self._tasks.get(job.id)
            if task is not None and not task.done():
                continue  # ours and alive; its heartbeat is merely late
            if job.search_id:
                search = await self.repo.get_search(job.search_id)
                if search is not None and search.is_running:
                    await self.repo.patch_search(
                        job.search_id,
                        {"status": SearchStatus.FAILED, "error": INTERRUPTED, "completed_at": now},
                    )
                await self.spend.settle_search(job.search_id, None)
            await self.repo.save_job(
                job.model_copy(
                    update={"status": JobStatus.FAILED, "error": INTERRUPTED, "finished_at": now}
                )
            )
            recovered += 1
            log.warning("job_recovered", extra={"job_id": job.id, "search_id": job.search_id})

        for search_id in await self.repo.unsettled_searches(before):
            await self.spend.settle_search(search_id, None)
        return recovered

    async def _watch(self) -> None:
        """The heartbeat of this process's jobs, and a periodic `recover`."""
        last_recovery = time.monotonic()
        interval = max(0.05, self.settings.job_heartbeat_seconds)
        while True:
            await asyncio.sleep(interval)
            try:
                alive = [job_id for job_id, task in self._tasks.items() if not task.done()]
                await self.repo.touch_jobs(self.instance_id, alive)
                due = (
                    time.monotonic() - last_recovery >= self.settings.job_recovery_interval_seconds
                )
                if self.settings.recover_interrupted_searches and due:
                    last_recovery = time.monotonic()
                    await self.recover()
            except asyncio.CancelledError:
                raise
            except Exception:
                # A database blip must not stop the heartbeat for good.
                log.exception("job_watch_failed")

    async def _execute(self, job: Job) -> None:
        now = datetime.now(UTC)
        job = job.model_copy(
            update={
                "status": JobStatus.RUNNING,
                "attempts": job.attempts + 1,
                "started_at": now,
                "instance_id": self.instance_id,
                "heartbeat_at": now,
            }
        )
        await self.repo.save_job(job)

        try:
            await run_search(job.search_id or "", pipeline=self._pipeline_factory(), job_id=job.id)
        except asyncio.CancelledError:
            # Shutdown. The reservation stays open, and `recover` settles it in full
            # on the next start: what the run spent last was never written down.
            await self._finish(job, JobStatus.CANCELLED)
            raise
        except Exception as error:
            log.exception("job_failed", extra={"job_id": job.id})
            await self._finish(job, JobStatus.FAILED, error=str(error))
            await self._settle(job)
        else:
            await self._finish(job, *await self._outcome(job))
            await self._settle(job)

    async def _settle(self, job: Job) -> None:
        """
        Close the reservation at what the run measured — its usage is final now.

        A failed run is the exception: it stopped between two usage writes, so what
        it spent last may be missing, and the reservation is kept in full instead.
        """
        if not job.search_id:
            return
        search = await self.repo.get_search(job.search_id)
        measured = (
            search.usage.estimated_cost_eur
            if search is not None and search.status is not SearchStatus.FAILED
            else None
        )
        await self.spend.settle_search(job.search_id, measured)

    async def _outcome(self, job: Job) -> tuple[JobStatus, str | None]:
        """
        The pipeline handles its own failures — a provider that never answered
        leaves a `failed` search and returns cleanly — so the job's status has to be
        read off the search. Otherwise the operator view says "succeeded" about a
        search that produced an error message.
        """
        search = await self.repo.get_search(job.search_id or "")
        if search is None:
            return JobStatus.FAILED, "The search disappeared while the job was running"
        if search.status is SearchStatus.FAILED:
            return JobStatus.FAILED, search.error
        if search.status is SearchStatus.CANCELLED:
            return JobStatus.CANCELLED, None
        return JobStatus.SUCCEEDED, None

    async def _finish(self, job: Job, status: JobStatus, error: str | None = None) -> None:
        current = await self.repo.get_job(job.id) or job
        # A cancel that landed while the last stage was finishing wins.
        if current.status is JobStatus.CANCELLED and status is JobStatus.SUCCEEDED:
            return
        await self.repo.save_job(
            current.model_copy(
                update={"status": status, "error": error, "finished_at": datetime.now(UTC)}
            )
        )
