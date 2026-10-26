"""Background task registry shared by the HTTP service and the MCP server."""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

log = logging.getLogger("aicut.tasks")


@dataclass
class Task:
    id: str
    name: str
    state: str = "running"  # running | done | error | cancelled
    progress: float = 0.0  # 0..100, -1 = indeterminate
    message: str = ""
    result: dict[str, Any] | None = None
    error: str = ""
    started: float = field(default_factory=time.time)
    finished: float | None = None
    handle: asyncio.Task | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "state": self.state,
                "progress": round(self.progress, 1), "message": self.message,
                "result": self.result, "error": self.error,
                "elapsed_sec": round((self.finished or time.time()) - self.started, 1)}


class TaskContext:
    def __init__(self, task: Task):
        self._task = task

    def progress(self, value: float, message: str | None = None) -> None:
        self._task.progress = value
        if message is not None:
            self._task.message = message


Runner = Callable[[TaskContext], Awaitable[dict[str, Any]]]


class TaskManager:
    def __init__(self, keep: int = 50):
        self._tasks: dict[str, Task] = {}
        self._ids = itertools.count(1)
        self._keep = keep

    def start(self, name: str, runner: Runner) -> Task:
        task = Task(id=f"t{next(self._ids)}", name=name, message="开始…")
        self._tasks[task.id] = task
        task.handle = asyncio.create_task(self._run(task, runner))
        self._prune()
        return task

    async def _run(self, task: Task, runner: Runner) -> None:
        try:
            task.result = await runner(TaskContext(task))
            task.state = "done"
            task.progress = 100
            task.message = "完成"
        except asyncio.CancelledError:
            task.state = "cancelled"
            task.message = "已取消"
            log.info("task %s (%s) cancelled", task.id, task.name)
        except Exception as e:  # reported to the client, not raised
            task.state = "error"
            task.error = str(e) or type(e).__name__
            log.warning("task %s (%s) failed:\n%s", task.id, task.name, traceback.format_exc())
        finally:
            task.finished = time.time()

    async def cancel_all(self, timeout: float = 10) -> None:
        """Cancels running tasks and waits for their cleanup (e.g. closing publish browser windows)."""
        handles = [t.handle for t in self._tasks.values() if t.state == "running" and t.handle and not t.handle.done()]
        for h in handles:
            h.cancel()
        if handles:
            await asyncio.wait(handles, timeout=timeout)

    def get(self, task_id: str) -> Task:
        if task_id not in self._tasks:
            raise KeyError(f"unknown task '{task_id}'")
        return self._tasks[task_id]

    def cancel(self, task_id: str) -> Task:
        task = self.get(task_id)
        if task.state == "running" and task.handle:
            task.handle.cancel()
        return task

    async def wait(self, task_id: str, timeout: float) -> Task:
        task = self.get(task_id)
        if task.handle and not task.handle.done():
            await asyncio.wait({task.handle}, timeout=timeout)
        return task

    def _prune(self) -> None:
        done = sorted((t for t in self._tasks.values() if t.state != "running"), key=lambda t: t.started)
        for t in done[:max(0, len(done) - self._keep)]:
            self._tasks.pop(t.id, None)
