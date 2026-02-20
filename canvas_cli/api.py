from __future__ import annotations

from urllib.parse import urlparse

import httpx
import typer

from .models import AssignmentItem, CanvasConfig


def normalize_base_url(base_url: str) -> str:
    return base_url.strip().rstrip("/")


def infer_host(base_url: str) -> str:
    return urlparse(base_url).netloc or base_url


def authorization_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def validate_token(base_url: str, token: str) -> dict:
    with httpx.Client(timeout=20) as client:
        response = client.get(
            f"{base_url}/api/v1/users/self/profile",
            headers=authorization_header(token),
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
        parts = [part.strip() for part in chunk.split(";")]
        if len(parts) < 2:
            continue
        url_part, rel_part = parts[0], parts[1]
        if rel_part == 'rel="next"' and url_part.startswith("<") and url_part.endswith(">"):
            return url_part[1:-1]
    return None


def get_paginated(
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


def assignment_url(base_url: str, course_id: int | str, assignment: dict) -> str:
    html_url = assignment.get("html_url")
    if isinstance(html_url, str) and html_url:
        return html_url

    assignment_id = assignment.get("id")
    return f"{base_url}/courses/{course_id}/assignments/{assignment_id}"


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


def planner_assignment_rows(
    client: httpx.Client,
    config: CanvasConfig,
    headers: dict[str, str],
    all_assignments: bool,
) -> list[AssignmentItem]:
    planner_filters = ["incomplete_items"] if not all_assignments else ["incomplete_items", "complete_items"]
    rows: list[AssignmentItem] = []

    for planner_filter in planner_filters:
        items = get_paginated(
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
                AssignmentItem(
                    course_name=str(item.get("context_name") or f"Course {course_id}"),
                    assignment_name=str(plannable.get("title") or plannable.get("name") or "Untitled"),
                    due_raw=plannable.get("due_at") or item.get("plannable_date"),
                    url=f"{config.base_url}/courses/{course_id}/assignments/{assignment_id}",
                    completed=_is_completed_planner_item(item),
                    assignment_key=f"{course_id}:{assignment_id}",
                )
            )

    return rows


def undated_assignment_rows(
    client: httpx.Client,
    config: CanvasConfig,
    headers: dict[str, str],
) -> list[AssignmentItem]:
    rows: list[AssignmentItem] = []
    courses = get_paginated(
        client,
        f"{config.base_url}/api/v1/courses",
        headers=headers,
        params={"enrollment_state": "active", "per_page": 100},
    )

    for course in courses:
        course_id = course.get("id")
        if not course_id:
            continue

        course_name = str(course.get("name", course_id))
        assignments = get_paginated(
            client,
            f"{config.base_url}/api/v1/courses/{course_id}/assignments",
            headers=headers,
            params={"per_page": 100, "include[]": "submission"},
        )

        for assignment in assignments:
            if assignment.get("due_at") is not None:
                continue

            rows.append(
                AssignmentItem(
                    course_name=course_name,
                    assignment_name=str(assignment.get("name", "Untitled")),
                    due_raw=None,
                    url=assignment_url(config.base_url, course_id, assignment),
                    completed=_is_completed_assignment(assignment),
                    assignment_key=f"{course_id}:{assignment.get('id')}",
                )
            )

    return rows
