from __future__ import annotations

import webbrowser
from datetime import UTC, datetime

import httpx
import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from .api import (
    authorization_header,
    infer_host,
    normalize_base_url,
    planner_assignment_rows,
    undated_assignment_rows,
    validate_token,
)
from .config import config_file, require_config, save_config
from .formatting import format_due_date, linked_assignment_text, parse_due_date
from .models import AssignmentItem, CanvasConfig

app = typer.Typer(help="Canvas LMS command line interface.", no_args_is_help=True)
console = Console()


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

    normalized_base_url = normalize_base_url(base_url)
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
        profile = validate_token(normalized_base_url, token)
        display_name = str(
            profile.get("short_name")
            or profile.get("name")
            or profile.get("sortable_name")
            or "Canvas User"
        )
        save_config(
            CanvasConfig(
                base_url=normalized_base_url,
                token=token,
                display_name=display_name,
                host=infer_host(normalized_base_url),
            )
        )
    except httpx.HTTPError as exc:
        raise typer.BadParameter(f"Canvas API request failed: {exc}") from exc

    console.print(f"Saved login config at [cyan]{config_file()}[/cyan].")


def _build_assignments(
    client: httpx.Client,
    config: CanvasConfig,
    headers: dict[str, str],
    all_assignments: bool,
) -> list[AssignmentItem]:
    planner_rows = planner_assignment_rows(client, config, headers, all_assignments)
    rows_by_key = {row.assignment_key: row for row in planner_rows}

    if all_assignments:
        for row in undated_assignment_rows(client, config, headers):
            rows_by_key.setdefault(row.assignment_key, row)

    return list(rows_by_key.values())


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
    config = require_config(console)
    headers = authorization_header(config.token)
    host = config.host or infer_host(config.base_url)
    display_name = config.display_name or "Canvas User"

    with httpx.Client(timeout=20) as client:
        try:
            rows_data = _build_assignments(client, config, headers, all_assignments)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {401, 403}:
                console.print(
                    "Stored login is invalid or expired. Run [bold]canvas login[/bold] again.",
                    style="red",
                )
                raise typer.Exit(code=1) from exc
            raise

    subtitle = "[bold]All Assignments[/bold]" if all_assignments else "[bold]Open Assignments[/bold]"
    console.print(
        Panel.fit(
            f"[bold cyan]{display_name}[/bold cyan]  [dim]@ {host}[/dim]\n{subtitle}",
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
    hidden_ignored_count = 0

    rows: list[tuple[tuple[int, datetime, str, str], str, Text, Text, Text, str, str]] = []
    for row_data in rows_data:
        if row_data.assignment_key in config.ignored_assignments:
            hidden_ignored_count += 1
            continue

        due_dt = parse_due_date(row_data.due_raw)
        is_undated = due_dt is None
        if not all_assignments and (row_data.completed or is_undated):
            continue

        if all_assignments and row_data.completed:
            shown_completed_count += 1
        if all_assignments and is_undated:
            shown_undated_count += 1

        course_name = row_data.course_name
        if course_name not in course_styles:
            course_styles[course_name] = course_palette[len(course_styles) % len(course_palette)]

        sort_due = due_dt if due_dt is not None else datetime.max.replace(tzinfo=UTC)
        assignment_cell = linked_assignment_text(row_data.assignment_name, row_data.url)
        if row_data.completed:
            assignment_cell.stylize("dim")
            assignment_cell.append("  (done)", style="green")

        rows.append(
            (
                (1 if is_undated else 0, sort_due, row_data.course_name, row_data.assignment_name),
                row_data.assignment_key,
                Text(course_name, style=f"bold {course_styles[course_name]}"),
                assignment_cell,
                format_due_date(row_data.due_raw),
                row_data.url,
                row_data.assignment_name,
            )
        )
        visible_count += 1

    rows.sort(key=lambda item: item[0])
    last_ls_rows: dict[str, dict[str, str]] = {}

    for index, (_, assignment_key, course_cell, assignment_cell, due_cell, url, assignment_name) in enumerate(
        rows, start=1
    ):
        table.add_row(str(index), course_cell, assignment_cell, due_cell)
        last_ls_rows[str(index)] = {
            "assignment_key": assignment_key,
            "assignment_name": assignment_name,
            "url": url,
        }

    config.last_ls_rows = last_ls_rows
    save_config(config)

    if visible_count == 0:
        message = (
            "No assignments found in active courses."
            if all_assignments
            else "No incomplete assignments with due dates found in active courses."
        )
        console.print(message)
        return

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
    if row is None:
        list_assignments()
        row_value = Prompt.ask("[bold]Row number to ignore[/bold]").strip()
        if not row_value.isdigit():
            raise typer.BadParameter("Please enter a valid numeric row number.")
        row = int(row_value)

    config = require_config(console)
    target = config.last_ls_rows.get(str(row))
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

    if assignment_key in config.ignored_assignments:
        console.print(f"[yellow]{assignment_name}[/yellow] is already ignored.")
        return

    config.ignored_assignments.add(assignment_key)
    save_config(config)
    console.print(f"Ignored [yellow]{assignment_name}[/yellow]. It will no longer appear in [bold]canvas ls[/bold].")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
