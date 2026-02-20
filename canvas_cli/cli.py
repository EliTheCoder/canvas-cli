from __future__ import annotations

import json
import os
import webbrowser
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx
import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

app = typer.Typer(help="Canvas LMS command line interface.", no_args_is_help=True)
console = Console()


@dataclass
class CanvasConfig:
    base_url: str
    token: str
    display_name: str | None = None
    host: str | None = None
    ignored_assignments: set[str] | None = None
    last_ls_rows: dict[str, dict[str, str]] | None = None


def _config_file() -> Path:
    config_root = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_root) if config_root else Path.home() / ".config"
    return base / "canvas-cli" / "config.json"


def _load_config() -> CanvasConfig | None:
    path = _config_file()
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    token = data.get("token") or data.get("access_token")
    base_url = data.get("base_url")
    if not token or not base_url:
        return None
    return CanvasConfig(
        base_url=base_url,
        token=token,
        display_name=data.get("display_name"),
        host=data.get("host"),
        ignored_assignments=set(data.get("ignored_assignments", [])),
        last_ls_rows=data.get("last_ls_rows", {}),
    )


def _save_config(config: CanvasConfig) -> None:
    path = _config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "base_url": config.base_url,
                "token": config.token,
                "display_name": config.display_name,
                "host": config.host,
                "ignored_assignments": sorted(config.ignored_assignments or set()),
                "last_ls_rows": config.last_ls_rows or {},
            },
            indent=2,
        )
    )


def _normalize_base_url(base_url: str) -> str:
    return base_url.strip().rstrip("/")


def _authorization_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _validate_token(base_url: str, token: str) -> dict:
    with httpx.Client(timeout=20) as client:
        response = client.get(
            f"{base_url}/api/v1/users/self/profile",
            headers=_authorization_header(token),
        )
    if response.status_code >= 400:
        raise typer.BadParameter("Canvas token was rejected. Check your token and base URL.")
    payload = response.json()
    if not isinstance(payload, dict):
        raise typer.BadParameter("Canvas profile response was invalid.")
    return payload


def _parse_next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for chunk in link_header.split(","):
        parts = [p.strip() for p in chunk.split(";")]
        if len(parts) < 2:
            continue
        url_part, rel_part = parts[0], parts[1]
        if rel_part == 'rel="next"' and url_part.startswith("<") and url_part.endswith(">"):
            return url_part[1:-1]
    return None


def _get_paginated(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    params: dict[str, str | int] | None = None,
) -> list[dict]:
    items: list[dict] = []
    next_url = url
    next_params = params

    while next_url:
        response = client.get(next_url, headers=headers, params=next_params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            break
        items.extend(payload)
        next_url = _parse_next_link(response.headers.get("Link"))
        next_params = None

    return items


@app.command()
def login(
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help="Canvas base URL (example: https://canvas.school.edu)",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        help="Canvas access token (if omitted, you'll be prompted securely)",
    ),
) -> None:
    """
    Save a manually generated Canvas API token in XDG config.
    """
    console.print(
        Panel.fit(
            "[bold]Canvas CLI Login[/bold]\n\n"
            "You will create a personal access token in Canvas and paste it here.\n"
            "The token is saved locally in your XDG config directory.",
            title="Setup",
            border_style="cyan",
        )
    )

    if not base_url:
        base_url = Prompt.ask(
            "[bold]Canvas site URL[/bold] [dim](example: https://canvas.school.edu)[/dim]"
        )

    normalized_base_url = _normalize_base_url(base_url)

    settings_url = f"{normalized_base_url}/profile/settings"
    console.print(
        "\n[bold]Step 1:[/bold] Open your Canvas profile settings page to create a new token:\n"
        f"[cyan]{settings_url}[/cyan]"
    )
    webbrowser.open(settings_url)
    console.print(
        "[bold]Step 2:[/bold] In Canvas, create a token and copy it.\n"
        "[bold]Step 3:[/bold] Paste it below."
    )

    if not token:
        token = Prompt.ask("[bold]Canvas API token[/bold]", password=True).strip()

    if not token:
        raise typer.BadParameter("No token provided.")

    try:
        profile = _validate_token(normalized_base_url, token)
        display_name = str(
            profile.get("short_name")
            or profile.get("name")
            or profile.get("sortable_name")
            or "Canvas User"
        )
        host = urlparse(normalized_base_url).netloc or normalized_base_url
        _save_config(
            CanvasConfig(
                base_url=normalized_base_url,
                token=token,
                display_name=display_name,
                host=host,
            )
        )
    except httpx.HTTPError as exc:
        raise typer.BadParameter(f"Canvas API request failed: {exc}") from exc

    console.print(f"Saved login config at [cyan]{_config_file()}[/cyan].")


def _require_config() -> CanvasConfig:
    config = _load_config()
    if config is None:
        console.print("Not logged in. Run [bold]canvas login[/bold] first.", style="red")
        raise typer.Exit(code=1)
    return config


def _parse_due_date(raw_due_at: str | None) -> datetime | None:
    if not raw_due_at:
        return None
    try:
        if raw_due_at.endswith("Z"):
            parsed = datetime.fromisoformat(raw_due_at.replace("Z", "+00:00"))
        else:
            parsed = datetime.fromisoformat(raw_due_at)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except ValueError:
        return None


def _format_due_date(raw_due_at: str | None) -> Text:
    if not raw_due_at:
        return Text("-", style="dim")

    due = _parse_due_date(raw_due_at)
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


def _assignment_url(base_url: str, course_id: int | str, assignment: dict) -> str:
    html_url = assignment.get("html_url")
    if isinstance(html_url, str) and html_url:
        return html_url
    assignment_id = assignment.get("id")
    return f"{base_url}/courses/{course_id}/assignments/{assignment_id}"


def _linked_assignment_text(label: str, url: str) -> Text:
    # Keep default visual styling while preserving click-through behavior.
    return Text(label, style=f"link {url}")


def _is_completed_assignment(assignment: dict) -> bool:
    if assignment.get("has_submitted_submissions") is True:
        return True
    submission = assignment.get("submission")
    if isinstance(submission, dict):
        if submission.get("submitted_at"):
            return True
        workflow_state = submission.get("workflow_state")
        if workflow_state in {"submitted", "graded", "pending_review"}:
            return True
    return False


def _is_completed_planner_item(item: dict) -> bool:
    submissions = item.get("submissions")
    if not isinstance(submissions, dict):
        return False
    return bool(
        submissions.get("submitted") or submissions.get("excused") or submissions.get("graded")
    )


def _planner_assignment_rows(
    client: httpx.Client,
    config: CanvasConfig,
    headers: dict[str, str],
    all_assignments: bool,
) -> list[dict]:
    planner_filters = (
        ["incomplete_items"] if not all_assignments else ["incomplete_items", "complete_items"]
    )
    rows: list[dict] = []

    for planner_filter in planner_filters:
        items = _get_paginated(
            client,
            f"{config.base_url}/api/v1/planner/items",
            headers=headers,
            params={"filter": planner_filter, "per_page": 100},
        )
        for item in items:
            if item.get("plannable_type") != "assignment":
                continue
            plannable = item.get("plannable") if isinstance(item.get("plannable"), dict) else {}
            course_id = item.get("course_id")
            assignment_id = plannable.get("id") or item.get("plannable_id")
            if not course_id or not assignment_id:
                continue
            rows.append(
                {
                    "course_name": str(item.get("context_name") or f"Course {course_id}"),
                    "assignment_name": str(
                        plannable.get("title") or plannable.get("name") or "Untitled"
                    ),
                    "due_raw": plannable.get("due_at") or item.get("plannable_date"),
                    "url": f"{config.base_url}/courses/{course_id}/assignments/{assignment_id}",
                    "completed": _is_completed_planner_item(item),
                    "assignment_key": f"{course_id}:{assignment_id}",
                }
            )
    return rows


def _undated_assignment_rows(
    client: httpx.Client,
    config: CanvasConfig,
    headers: dict[str, str],
) -> list[dict]:
    rows: list[dict] = []
    courses = _get_paginated(
        client,
        f"{config.base_url}/api/v1/courses",
        headers=headers,
        params={"enrollment_state": "active", "per_page": 100},
    )
    for course in courses:
        course_id = course.get("id")
        course_name = str(course.get("name", course_id))
        if not course_id:
            continue
        assignments = _get_paginated(
            client,
            f"{config.base_url}/api/v1/courses/{course_id}/assignments",
            headers=headers,
            params={"per_page": 100, "include[]": "submission"},
        )
        for assignment in assignments:
            if assignment.get("due_at") is not None:
                continue
            rows.append(
                {
                    "course_name": course_name,
                    "assignment_name": str(assignment.get("name", "Untitled")),
                    "due_raw": None,
                    "url": _assignment_url(config.base_url, course_id, assignment),
                    "completed": _is_completed_assignment(assignment),
                    "assignment_key": f"{course_id}:{assignment.get('id')}",
                }
            )
    return rows


@app.command(name="ls")
def list_assignments(
    all_assignments: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Show completed and undated assignments too.",
    ),
) -> None:
    """
    List assignments for active courses.
    """
    config = _require_config()
    headers = _authorization_header(config.token)
    host = config.host or (urlparse(config.base_url).netloc or config.base_url)
    display_name = config.display_name or "Canvas User"

    with httpx.Client(timeout=20) as client:
        try:
            rows_data = _planner_assignment_rows(client, config, headers, all_assignments)
            if all_assignments:
                rows_data.extend(_undated_assignment_rows(client, config, headers))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                console.print(
                    "Stored login is invalid or expired. Run [bold]canvas login[/bold] again.",
                    style="red",
                )
                raise typer.Exit(code=1) from exc
            raise

        banner_subtitle = (
            "[bold]All Assignments[/bold]" if all_assignments else "[bold]Open Assignments[/bold]"
        )
        console.print(
            Panel.fit(
                f"[bold cyan]{display_name}[/bold cyan]  [dim]@ {host}[/dim]\n{banner_subtitle}",
                border_style="blue",
                padding=(0, 2),
            )
        )

        table = Table(expand=True, highlight=False)
        table.row_styles = ["", "dim"]
        table.add_column("#", no_wrap=True, justify="right", style="bold")
        table.add_column(
            "Course",
            ratio=2,
            min_width=14,
            max_width=26,
            no_wrap=True,
            overflow="ellipsis",
        )
        table.add_column("Assignment", ratio=4, min_width=22, overflow="ellipsis")
        table.add_column("Due", no_wrap=True)
        course_palette = [
            "cyan",
            "magenta",
            "green",
            "yellow",
            "blue",
            "bright_cyan",
            "bright_magenta",
            "bright_green",
            "bright_blue",
            "orange3",
        ]
        course_styles: dict[str, str] = {}

        visible_count = 0
        shown_completed_count = 0
        shown_undated_count = 0
        ignored_assignments = config.ignored_assignments or set()
        hidden_ignored_count = 0
        rows: list[tuple[tuple[int, datetime, str, str], str, Text, Text, Text, str, str]] = []
        for row_data in rows_data:
            assignment_key = str(row_data.get("assignment_key", ""))
            if assignment_key and assignment_key in ignored_assignments:
                hidden_ignored_count += 1
                continue
            course_name_str = row_data["course_name"]
            if course_name_str not in course_styles:
                course_styles[course_name_str] = course_palette[
                    len(course_styles) % len(course_palette)
                ]
            due_raw = row_data["due_raw"]
            is_completed = bool(row_data["completed"])
            due_dt = _parse_due_date(due_raw)
            is_undated = due_dt is None

            if not all_assignments and (is_completed or is_undated):
                continue

            if all_assignments and is_completed:
                shown_completed_count += 1
            if all_assignments and is_undated:
                shown_undated_count += 1

            assignment_name = row_data["assignment_name"]
            sort_due = due_dt if due_dt is not None else datetime.max.replace(tzinfo=UTC)
            assignment_cell = _linked_assignment_text(assignment_name, row_data["url"])
            if is_completed:
                assignment_cell.stylize("dim")
                assignment_cell.append("  (done)", style="green")
            rows.append(
                (
                    (
                        1 if due_dt is None else 0,
                        sort_due,
                        course_name_str,
                        assignment_name,
                    ),
                    assignment_key,
                    Text(course_name_str, style=f"bold {course_styles[course_name_str]}"),
                    assignment_cell,
                    _format_due_date(due_raw),
                    row_data["url"],
                    assignment_name,
                )
            )
            visible_count += 1

    if visible_count == 0:
        if all_assignments:
            console.print("No assignments found in active courses.")
        else:
            console.print("No incomplete assignments with due dates found in active courses.")
    else:
        rows.sort(key=lambda item: item[0])
        last_ls_rows: dict[str, dict[str, str]] = {}
        for index, (
            _,
            assignment_key,
            course_cell,
            assignment_cell,
            due_cell,
            url,
            assignment_name,
        ) in enumerate(rows, start=1):
            table.add_row(str(index), course_cell, assignment_cell, due_cell)
            if assignment_key:
                last_ls_rows[str(index)] = {
                    "assignment_key": assignment_key,
                    "assignment_name": assignment_name,
                    "url": url,
                }
        config.last_ls_rows = last_ls_rows
        _save_config(config)
        if all_assignments:
            table.caption = (
                f"{visible_count} assignment(s) shown"
                f" | {shown_completed_count} completed"
                f" | {shown_undated_count} undated"
                f" | {hidden_ignored_count} ignored"
            )
        else:
            table.caption = (
                f"{visible_count} incomplete assignment(s) with due dates shown"
                f" | {hidden_ignored_count} ignored"
            )
        console.print(table)


@app.command()
def ignore(
    row: int | None = typer.Argument(
        None,
        help="Row number from the most recent `canvas ls` output.",
    ),
) -> None:
    """
    Ignore an assignment so it no longer appears in `canvas ls`.
    """
    _require_config()
    if row is None:
        list_assignments()
        row_value = Prompt.ask("[bold]Row number to ignore[/bold]").strip()
        if not row_value.isdigit():
            raise typer.BadParameter("Please enter a valid numeric row number.")
        row = int(row_value)

    config = _require_config()
    cache = config.last_ls_rows or {}
    target = cache.get(str(row))
    if not target:
        console.print(
            "Could not find that row in cached list output. Run [bold]canvas ls[/bold] and try again.",
            style="red",
        )
        raise typer.Exit(code=1)

    assignment_key = target.get("assignment_key")
    assignment_name = target.get("assignment_name", "Assignment")
    if not assignment_key:
        console.print(
            "Cached row is missing assignment metadata. Run [bold]canvas ls[/bold] again.",
            style="red",
        )
        raise typer.Exit(code=1)

    ignored_assignments = config.ignored_assignments or set()
    if assignment_key in ignored_assignments:
        console.print(f"[yellow]{assignment_name}[/yellow] is already ignored.")
        return

    ignored_assignments.add(assignment_key)
    config.ignored_assignments = ignored_assignments
    _save_config(config)
    console.print(
        f"Ignored [yellow]{assignment_name}[/yellow]. It will no longer appear in [bold]canvas ls[/bold]."
    )


def main() -> None:
    app()


if __name__ == "__main__":
    main()
