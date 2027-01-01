"""Testserver, dessen Werkzeuge als Aufgaben im Hintergrund laufen (Erweiterung io.modelcontextprotocol/tasks).

Start: aufgaben.py PORT
"""

import asyncio
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from mcp import Method
from mcp.server.extension import Extension
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, RequestParams, Result, ToolAnnotations

LESEN = ToolAnnotations(read_only_hint=True)


class TaskRef(RequestParams):
    task_id: str


class TaskAnswers(TaskRef):
    input_responses: dict[str, Any]


class TaskView(Result):
    result_type: str = "complete"
    task_id: str
    status: str
    status_message: str | None = None
    created_at: str
    last_updated_at: str
    ttl_ms: int | None = 60_000
    poll_interval_ms: int = 100
    input_requests: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


@dataclass
class Task:
    id: str
    status: str = "working"
    message: str = ""
    requests: dict[str, Any] = field(default_factory=dict)
    answers: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    created: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def view(self, result_type: str = "complete") -> TaskView:
        return TaskView(
            result_type=result_type,
            task_id=self.id,
            status=self.status,
            status_message=self.message or None,
            created_at=self.created,
            last_updated_at=datetime.now(UTC).isoformat(),
            input_requests=self.requests or None,
            result=self.result,
            error=self.error,
        )


class Tasks(Extension):
    identifier = "io.modelcontextprotocol/tasks"

    def __init__(self) -> None:
        self.tasks: dict[str, Task] = {}
        self.running: set[asyncio.Task[None]] = set()

    def methods(self):
        return [
            Method("tasks/get", TaskRef, TaskView, name_param="taskId").server_binding(self.get),
            Method("tasks/update", TaskAnswers, Result, name_param="taskId").server_binding(self.update),
            Method("tasks/cancel", TaskRef, Result, name_param="taskId").server_binding(self.cancel),
        ]

    def find(self, task_id: str) -> Task:
        if task_id not in self.tasks:
            raise MCPError(INVALID_PARAMS, f"Unknown task {task_id}")
        return self.tasks[task_id]

    async def get(self, _ctx, params: TaskRef) -> TaskView:
        return self.find(params.task_id).view()

    async def update(self, _ctx, params: TaskAnswers) -> Result:
        task = self.find(params.task_id)
        task.answers |= params.input_responses
        for key in params.input_responses:
            task.requests.pop(key, None)
        return Result()

    async def cancel(self, _ctx, params: TaskRef) -> Result:
        self.find(params.task_id).status = "cancelled"
        return Result()

    async def intercept_tool_call(self, params, ctx, call_next):
        if params.name != "research":
            return await call_next(ctx)
        task = Task(f"task-{len(self.tasks) + 1}")
        self.tasks[task.id] = task
        work = asyncio.create_task(self.work(task, **params.arguments))
        self.running.add(work)
        work.add_done_callback(self.running.discard)
        return task.view("task")

    async def work(self, task: Task, topic: str, seconds: float) -> None:
        """Das Thema bestimmt den Verlauf: „frage“ fragt nach, „fehler“ scheitert, „weg“ geht verloren, alles andere gelingt."""
        for step in ("Quellen suchen", "Quellen lesen"):
            task.message = step
            await asyncio.sleep(seconds / 2)
        if topic == "weg":
            del self.tasks[task.id]
            return
        if topic == "frage":
            schema = {"type": "object", "properties": {"depth": {"type": "integer", "title": "Tiefe"}}, "required": ["depth"]}
            params = {"mode": "form", "message": "Wie tief soll ich suchen?", "requestedSchema": schema}
            task.requests["depth"] = {"method": "elicitation/create", "params": params}
            task.status = "input_required"
            while "depth" not in task.answers and task.status != "cancelled":
                await asyncio.sleep(0.02)
        if task.status == "cancelled":
            return
        if topic == "fehler":
            task.status, task.error = "failed", {"code": -32000, "message": "Zu wenig Quellen"}
            return
        text = f"Bericht über {topic}, Antworten: {task.answers}"
        task.result = {"content": [{"type": "text", "text": text}], "isError": False}
        task.status = "completed"


tasks = Tasks()
server = MCPServer("Aufgaben", log_level=None, extensions=[tasks])


@server.tool(title="Recherche", annotations=LESEN, structured_output=False)
async def research(topic: str, seconds: float) -> str:
    """Recherchiert lange und läuft deshalb als Aufgabe."""
    raise NotImplementedError


@server.tool(title="Stand der Aufgaben", annotations=LESEN)
async def list_tasks() -> str:
    """Zustand aller Aufgaben."""
    return ", ".join(f"{task.id}={task.status}" for task in tasks.tasks.values())


if __name__ == "__main__":
    server.run("streamable-http", port=int(sys.argv[1]))
