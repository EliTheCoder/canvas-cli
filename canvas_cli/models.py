from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CanvasConfig:
    base_url: str
    token: str
    display_name: str | None = None
    host: str | None = None
    ignored_assignments: set[str] = field(default_factory=set)
    last_ls_rows: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class AssignmentItem:
    course_name: str
    assignment_name: str
    due_raw: str | None
    url: str
    completed: bool
    assignment_key: str
