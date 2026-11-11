import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, Optional

logger = logging.getLogger(__name__)


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_REVIEW = "awaiting_review"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class Job:
    id: str
    status: JobStatus = JobStatus.QUEUED
    stage: str = "queued"
    error: Optional[str] = None
    outputs: Dict[str, str] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    review_pending: bool = False


class JobManager:
    """Runs karaoke-gen pipeline jobs on a background worker pool.

    Single worker by default: the pipeline is GPU/CPU heavy (Whisper, audio
    separation) and this is a personal single-container deployment, not a
    multi-tenant service. Swap max_workers or the executor type here if that
    ever needs to change — kept as a plain class specifically so that's a
    one-line change, not a rewrite.
    """

    def __init__(self, max_workers: int = 1):
        self._jobs: Dict[str, Job] = {}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="karaoke-job")

    def create(self) -> Job:
        job = Job(id=str(uuid.uuid4()))
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def get_active_job(self) -> Optional[Job]:
        """Returns whichever job is queued/running/awaiting review, if any.

        Used by the frontend to refuse a second concurrent submission (this
        JobManager only ever has one worker - see max_workers below - so a
        second job would just sit queued, invisibly, behind the first) and
        to resume watching an in-progress job after a page reload, since the
        job itself keeps running server-side even though the browser lost
        track of its id. Dict iteration order is insertion order in Python,
        so this naturally finds the oldest still-active job first.
        """
        with self._lock:
            for job in self._jobs.values():
                if job.status in (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.AWAITING_REVIEW):
                    return job
        return None

    def set_stage(self, job_id: str, stage: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.stage = stage

    def set_review_pending(self, job_id: str, pending: bool) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.review_pending = pending
                job.status = JobStatus.AWAITING_REVIEW if pending else JobStatus.RUNNING
                job.stage = "awaiting lyric review" if pending else "reviewed, continuing"

    def submit(self, job_id: str, fn: Callable[[], Dict[str, str]]) -> None:
        def _run():
            with self._lock:
                job = self._jobs[job_id]
                job.status = JobStatus.RUNNING
            try:
                outputs = fn()
                with self._lock:
                    job.outputs = outputs
                    job.status = JobStatus.COMPLETED
                    job.stage = "completed"
            except Exception as e:
                logger.exception(f"Job {job_id} failed")
                with self._lock:
                    job.error = str(e)
                    job.status = JobStatus.FAILED
                    job.stage = "failed"

        self._executor.submit(_run)


job_manager = JobManager()
