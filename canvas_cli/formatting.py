from __future__ import annotations

from datetime import UTC, datetime, timedelta

from rich.text import Text


def parse_due_date(raw_due_at: str | None) -> datetime | None:
    if not raw_due_at:
        return None

    try:
        parsed = datetime.fromisoformat(raw_due_at.replace("Z", "+00:00"))
    except ValueError:
        return None

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def format_due_date(raw_due_at: str | None) -> Text:
    if not raw_due_at:
        return Text("-", style="dim")

    due = parse_due_date(raw_due_at)
    if due is None:
        return Text(raw_due_at)

    local_due = due.astimezone()
    due_text = Text(local_due.strftime("%Y-%m-%d %I:%M %p"))
    now = datetime.now(UTC)
    if due < now:
        due_text.stylize("bold red")
    elif due <= now + timedelta(days=2):
        due_text.stylize("yellow")
    return due_text


def linked_assignment_text(label: str, url: str) -> Text:
    return Text(label, style=f"link {url}")
