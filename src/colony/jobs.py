"""Jobs as queue tasks. A job is owned by the manager, which hands its steps to workers."""

from __future__ import annotations

from pydantic import BaseModel, Field

from colony.agents import JobSpec
from colony.logs import EventLog
from colony.schemas import Role, TaskSpec
from colony.store import Store


class JobInput(BaseModel):
    """What you submit. `tests` are the acceptance tests; the executor never sees them."""

    name: str = Field(min_length=1, max_length=100)
    module: str = Field(pattern=r"^[a-z_][a-z0-9_]{0,40}$")
    spec: str = Field(min_length=1, max_length=6000)
    tests: str = Field(min_length=1, max_length=20000)
    priority: int = Field(default=5, ge=0, le=9)
    max_tokens: int = Field(default=1024, ge=256, le=6144)  # executor reply budget
    # the model to start on; None means the worker's own. Art data modules start on the
    # smart one: qwen3:8b finished 6 of 49 of them, qwen3:14b 6 of 12, and every switch between
    # two models costs a reload
    model: str | None = Field(default=None, pattern=r"^[\w.:/-]{1,60}$")

    def to_task(self) -> TaskSpec:
        return TaskSpec(
            role=Role.MANAGER,
            title=f"job: {self.name}",
            instructions=self.spec,
            inputs={"job": self.model_dump(exclude={"priority"})},
            priority=self.priority,
            # A second attempt only happens if a worker dies mid-job (its lease runs out).
            # A job that simply fails has already had the manager's retries.
            max_attempts=2,
            timeout_s=300,  # lease; the worker renews it while it works
        )

    @classmethod
    def from_job_spec(cls, job: JobSpec, priority: int = 5) -> JobInput:
        return cls(
            name=job.name, module=job.module, spec=job.spec, tests=job.tests, priority=priority
        )


def start_model(task: TaskSpec, default: str) -> str:
    """The model a worker starts this job on."""
    return JobInput.model_validate(task.inputs["job"]).model or default


def job_from_task(task: TaskSpec) -> JobSpec:
    j = JobInput.model_validate(task.inputs["job"])
    return JobSpec(j.name, j.module, j.spec, j.tests, j.max_tokens)


def submit(store: Store, log: EventLog, job: JobInput) -> str:
    task_id = store.enqueue(job.to_task())
    log.emit("job.submitted", task_id=task_id, job=job.name)
    return task_id
