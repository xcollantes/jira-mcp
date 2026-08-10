"""Jira MCP tool helper functions.

All tool implementations for interacting with Jira via jira-cli.
"""

import json
import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from src.models.jira_actions import (
    AddCommentResult,
    AddToEpicResult,
    AddToSprintResult,
    AssignToMeResult,
    CreateTicketResult,
    CreateTicketsResult,
    DeleteCommentResult,
    DeleteTicketResult,
    EditTicketResult,
    HealthCheckResult,
    LinkIssuesResult,
    ListSprintsResult,
    ListTransitionsResult,
    MoveTicketResult,
    RemoveFromEpicResult,
    RemoveFromSprintResult,
    Sprint,
    TicketCreateSpec,
    TransitionInfo,
    UpdateCommentResult,
    UpdateDescriptionResult,
)
from src.models.jira_tickets import (
    AdfDocument,
    JiraComment,
    JiraTicket,
    JiraTicketDetail,
    normalize_status,
)
from src.tools.jira_executor import CommandResult, execute_jira_command

logger: logging.Logger = logging.getLogger(__name__)

_HTML_COMMENT_RE = re.compile(
    r"<\s*(p|div|table|ul|ol|h[1-6]|br|span|b|strong|em|code)\b",
    re.IGNORECASE,
)


def _looks_like_html(text: str) -> bool:
    """Return True if text appears to be HTML (e.g. LTR-styled Jira bodies)."""
    return bool(_HTML_COMMENT_RE.search(text or ""))


def _resolve_jira_server() -> str | None:
    """Resolve Jira base URL from env or jira-cli config.yml."""
    for key in ("JIRA_SERVER", "JIRA_URL", "JIRA_HOST"):
        value = os.getenv(key)
        if value:
            return value.rstrip("/")

    config_candidates = [
        Path(os.getenv("JIRA_CONFIG_FILE", "")),
        Path.home() / "snap/jira-cli/current/.config/.jira/.config.yml",
        Path.home() / ".config/.jira/.config.yml",
    ]
    for path in config_candidates:
        if not path or not path.is_file():
            continue
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith("server:"):
                    return line.split(":", 1)[1].strip().strip("'\"").rstrip("/")
        except OSError:
            continue
    return None


def _jira_auth_headers() -> dict[str, str]:
    """Build Authorization headers for Jira REST from env."""
    token = os.getenv("JIRA_API_TOKEN")
    if not token:
        raise ValueError("JIRA_API_TOKEN is required for Jira REST calls")

    auth_type = (os.getenv("JIRA_AUTH_TYPE") or "bearer").lower()
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if auth_type == "bearer":
        headers["Authorization"] = f"Bearer {token}"
        return headers

    email = os.getenv("JIRA_USER_EMAIL") or os.getenv("JIRA_LOGIN")
    if email:
        import base64

        raw = f"{email}:{token}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    else:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _jira_rest_json(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
) -> Any:
    """Call Jira REST API v2 and return parsed JSON (or None for empty body)."""
    server = _resolve_jira_server()
    if not server:
        raise ValueError(
            "Could not resolve Jira server URL "
            "(set JIRA_SERVER or configure jira-cli)"
        )

    headers = _jira_auth_headers()
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(
        f"{server}{path}",
        data=body,
        headers=headers,
        method=method,
    )
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read()
            if not raw:
                return None
            return json.loads(raw.decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise ValueError(
            f"Jira REST {method} {path} failed: HTTP {exc.code}: {detail}"
        ) from exc
    except URLError as exc:
        raise ValueError(f"Jira REST {method} {path} failed: {exc.reason}") from exc


def _add_comment_via_rest(ticket_key: str, comment: str) -> None:
    """POST a comment body as-is (preserves HTML) via Jira REST API v2.

    jira-cli always runs md.ToJiraMD() on comments (pkg/jira/issue.go), which
    strips HTML such as ``dir="ltr"``. REST bypasses that conversion.
    """
    _jira_rest_json(
        "POST",
        f"/rest/api/2/issue/{ticket_key}/comment",
        {"body": comment},
    )


def _update_comment_via_rest(
    ticket_key: str, comment_id: str, comment: str
) -> None:
    """PUT a comment body as-is via Jira REST API v2.

    jira-cli has no comment update command; REST is required. Using REST also
    preserves HTML (e.g. ``dir="ltr"``) that ToJiraMD would strip.
    """
    _jira_rest_json(
        "PUT",
        f"/rest/api/2/issue/{ticket_key}/comment/{comment_id}",
        {"body": comment},
    )


def _delete_comment_via_rest(ticket_key: str, comment_id: str) -> None:
    """DELETE a comment via Jira REST API v2.

    jira-cli has no comment delete command; REST is required.
    """
    _jira_rest_json(
        "DELETE",
        f"/rest/api/2/issue/{ticket_key}/comment/{comment_id}",
    )


def _update_description_via_rest(ticket_key: str, description: str) -> None:
    """PUT issue description as-is (preserves HTML) via Jira REST API v2."""
    _jira_rest_json(
        "PUT",
        f"/rest/api/2/issue/{ticket_key}",
        {"fields": {"description": description}},
    )


def _build_jql_from_params(
    jql: str | None = None,
    assigned_to_me: bool | None = None,
    unassigned: bool | None = None,
    status: str | None = None,
    project: str | None = None,
    created_recently: bool | None = None,
    updated_recently: bool | None = None,
) -> str | None:
    """Build JQL query from semantic parameters.

    Args:
        jql: Raw JQL query (overrides other params if provided).
        assigned_to_me: Filter to tickets assigned to current user.
        unassigned: Filter to unassigned tickets.
        status: Filter by status.
        project: Filter by project key.
        created_recently: Filter to tickets created in last 7 days.
        updated_recently: Filter to tickets updated in last 7 days.

    Returns:
        JQL query string or None if no filters.
    """
    if jql:
        return jql

    conditions: list[str] = []

    # Assignee filters.
    if assigned_to_me:
        conditions.append("assignee = currentUser()")
    elif unassigned:
        conditions.append("assignee is EMPTY")

    # Status filter - normalize common statuses, but accept any string.
    if status:
        jira_status = normalize_status(status)
        conditions.append(f'status = "{jira_status}"')

    # Project filter.
    if project:
        conditions.append(f"project = {project}")

    # Date filters.
    if created_recently:
        conditions.append("created >= -7d")
    if updated_recently:
        conditions.append("updated >= -7d")

    return " AND ".join(conditions) if conditions else None


_ORDER_BY_IN_JQL_RE = re.compile(
    r"^(.*?)\s+ORDER\s+BY\s+(.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _split_jql_order_by(
    jql: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Strip trailing ORDER BY from JQL for jira-cli --jql + --order-by.

    jira-cli applies --order-by by appending ORDER BY to the query. If the
    raw JQL already contains ORDER BY, the API returns 400
    ("Expecting ',' but got 'ORDER'"). Move ordering to CLI flags instead.

    Returns:
        Tuple of (jql_without_order, order_field, direction) where direction
        is 'asc', 'desc', or None.
    """
    if not jql:
        return None, None, None
    match = _ORDER_BY_IN_JQL_RE.match(jql.strip())
    if not match:
        return jql, None, None
    base = match.group(1).strip()
    order_expr = match.group(2).strip()
    first = order_expr.split(",")[0].strip()
    parts = first.split()
    field = parts[0] if parts else None
    direction: str | None = None
    if len(parts) >= 2 and parts[1].lower() in ("asc", "desc"):
        direction = parts[1].lower()
    return (base or None), field, direction


def list_tickets(
    jql: str | None = None,
    limit: int = 20,
    assigned_to_me: bool | None = None,
    unassigned: bool | None = None,
    status: str | None = None,
    project: str | None = None,
    created_recently: bool | None = None,
    updated_recently: bool | None = None,
    order_by: str | None = None,
    order_direction: str | None = None,
) -> list[JiraTicket]:
    """List Jira tickets with optional filters.

    Args:
        jql: Raw JQL query (advanced users only). Trailing ORDER BY is
            stripped and mapped to --order-by (prefer order_by /
            order_direction tool args).
        limit: Maximum number of tickets to return.
        assigned_to_me: Show only tickets assigned to me.
        unassigned: Show only unassigned tickets.
        status: Filter by status.
        project: Filter by project key (e.g., 'PROJ').
        created_recently: Show tickets created in the last 7 days.
        updated_recently: Show tickets updated in the last 7 days.
        order_by: Sort tickets by field (created, updated, priority).
        order_direction: Sort direction (asc, desc).

    Returns:
        List of JiraTicket objects.
    """
    jql_for_build = jql
    jql_order_field: str | None = None
    jql_order_dir: str | None = None
    if jql:
        jql_for_build, jql_order_field, jql_order_dir = _split_jql_order_by(
            jql
        )

    built_jql = _build_jql_from_params(
        jql=jql_for_build,
        assigned_to_me=assigned_to_me,
        unassigned=unassigned,
        status=status,
        project=project,
        created_recently=created_recently,
        updated_recently=updated_recently,
    )

    args = [
        "issue",
        "list",
        "--no-headers",
        "--plain",
        "--columns",
        "key,summary,status,priority,type,assignee",
    ]

    if built_jql:
        args.extend(["--jql", built_jql])

    # Prefer explicit tool args; otherwise use ORDER BY stripped from JQL.
    effective_order_by = order_by or jql_order_field
    effective_order_dir = order_direction or jql_order_dir

    if effective_order_by:
        args.extend(["--order-by", effective_order_by])
        if effective_order_dir == "asc":
            args.append("--reverse")

    if limit > 0:
        args.extend(["--paginate", f"0:{limit}"])

    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        # Check if it's just "No result found" which is not an error.
        if "No result found" in result.stderr:
            return []
        raise ValueError(f"Failed to list tickets: {result.stderr}")

    # Parse the plain text output.
    lines = [line for line in result.stdout.strip().split("\n") if line.strip()]

    tickets: list[JiraTicket] = []
    for line in lines:
        # jira-cli output is tab-separated in plain mode.
        columns = [col.strip() for col in line.split("\t") if col.strip()]

        if len(columns) >= 5:
            tickets.append(
                JiraTicket(
                    key=columns[0],
                    summary=columns[1],
                    status=columns[2],
                    priority=columns[3],
                    type=columns[4],
                    assignee=columns[5] if len(columns) > 5 else None,
                )
            )

    return tickets


def _convert_adf_to_text(adf: AdfDocument) -> str:
    """Convert Atlassian Document Format to plain text.

    Args:
        adf: ADF document as a dictionary.

    Returns:
        Plain text representation.
    """
    parts: list[str] = []

    def process_inline_content(nodes: list[dict[str, Any]]) -> str:
        result: list[str] = []
        for node in nodes:
            if node.get("type") == "text":
                text = node.get("text", "")
                marks = node.get("marks", [])
                for mark in marks:
                    mark_type = mark.get("type")
                    if mark_type == "strong":
                        text = f"**{text}**"
                    elif mark_type == "em":
                        text = f"*{text}*"
                    elif mark_type == "code":
                        text = f"`{text}`"
                    elif mark_type == "strike":
                        text = f"~~{text}~~"
                result.append(text)
            elif node.get("type") == "hardBreak":
                result.append("\n")
        return "".join(result)

    content = adf.get("content", [])
    for block in content:
        block_type = block.get("type")

        if block_type == "paragraph":
            block_content = block.get("content", [])
            if block_content:
                text = process_inline_content(block_content)
                if text:
                    parts.append(text)

        elif block_type == "heading":
            level = block.get("attrs", {}).get("level", 1)
            block_content = block.get("content", [])
            if block_content:
                prefix = "#" * level
                text = process_inline_content(block_content)
                if text:
                    parts.append(f"{prefix} {text}")

        elif block_type == "bulletList":
            list_items: list[str] = []
            for item in block.get("content", []):
                item_parts: list[str] = []
                for p in item.get("content", []):
                    if p.get("type") == "paragraph" and p.get("content"):
                        item_parts.append(process_inline_content(p["content"]))
                if item_parts:
                    list_items.append(f"- {' '.join(item_parts)}")
            if list_items:
                parts.append("\n".join(list_items))

        elif block_type == "orderedList":
            start_num = block.get("attrs", {}).get("start", 1)
            list_items = []
            for idx, item in enumerate(block.get("content", [])):
                item_parts = []
                for p in item.get("content", []):
                    if p.get("type") == "paragraph" and p.get("content"):
                        item_parts.append(process_inline_content(p["content"]))
                if item_parts:
                    list_items.append(
                        f"{start_num + idx}. {' '.join(item_parts)}"
                    )
            if list_items:
                parts.append("\n".join(list_items))

        elif block_type == "codeBlock":
            lang = block.get("attrs", {}).get("language", "")
            code_parts: list[str] = []
            for text_node in block.get("content", []):
                code_parts.append(text_node.get("text", ""))
            code = "".join(code_parts)
            parts.append(f"```{lang}\n{code}\n```")

        elif block_type == "rule":
            parts.append("---")

        elif block_type == "blockquote":
            quoted_lines: list[str] = []
            for p in block.get("content", []):
                if p.get("type") == "paragraph" and p.get("content"):
                    quoted_lines.append(
                        f"> {process_inline_content(p['content'])}"
                    )
            if quoted_lines:
                parts.append("\n".join(quoted_lines))

    return "\n\n".join(parts)


def get_ticket(ticket_key: str, comments: int = 5) -> JiraTicketDetail:
    """Get detailed information about a Jira ticket.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).
        comments: Number of comments to include.

    Returns:
        JiraTicketDetail with full ticket information.
    """
    args = ["issue", "view", ticket_key, "--raw"]

    if comments > 0:
        args.extend(["--comments", str(comments)])

    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        raise ValueError(f"Failed to get ticket {ticket_key}: {result.stderr}")

    try:
        raw_data: dict[str, Any] = json.loads(result.stdout)
    except json.JSONDecodeError as e:
        raise ValueError(
            f"Failed to parse jira response: {result.stdout}"
        ) from e
    except Exception:
        raise ValueError(f"Failed to get ticket {ticket_key}: {result.stdout}")

    fields: dict[str, Any] = raw_data.get("fields", {})

    # Extract description: Cloud ADF (dict) or Server/DC HTML/wiki (str).
    description_text: str = ""
    description = fields.get("description")
    if description and isinstance(description, dict):
        description_text = _convert_adf_to_text(description)
    elif isinstance(description, str):
        description_text = description
    elif description is not None:
        description_text = str(description)

    # Extract comments.
    comment_data = fields.get("comment", {}).get("comments", [])
    ticket_comments: list[JiraComment] = []
    for c in comment_data:
        # Convert comment body from ADF format if needed.
        comment_body = c.get("body", "")
        if isinstance(comment_body, dict):
            comment_body = _convert_adf_to_text(comment_body)
        elif not isinstance(comment_body, str):
            comment_body = str(comment_body)

        raw_id = c.get("id")
        ticket_comments.append(
            JiraComment(
                id=str(raw_id) if raw_id is not None else None,
                author=c.get("author", {}).get("displayName", "Unknown"),
                created=c.get("created", ""),
                body=comment_body,
            )
        )

    return JiraTicketDetail(
        key=raw_data.get("key", ""),
        summary=fields.get("summary", ""),
        status=fields.get("status", {}).get("name", ""),
        priority=fields.get("priority", {}).get("name", ""),
        type=fields.get("issuetype", {}).get("name", ""),
        assignee=(
            fields.get("assignee", {}).get("displayName")
            if fields.get("assignee")
            else None
        ),
        reporter=(
            fields.get("reporter", {}).get("displayName")
            if fields.get("reporter")
            else None
        ),
        created=fields.get("created", ""),
        updated=fields.get("updated", ""),
        description=description_text,
        comments=ticket_comments,
    )


def create_ticket(
    project: str,
    issue_type: str,
    summary: str,
    description: str | None = None,
    priority: str | None = None,
    assignee: str | None = None,
    labels: list[str] | None = None,
    components: list[str] | None = None,
    epic: str | None = None,
) -> CreateTicketResult:
    """Create a new Jira ticket.

    Args:
        project: Jira project key (e.g., PROJ).
        issue_type: Issue type (e.g., Bug, Story, Task).
        summary: Issue summary/title.
        description: Issue description (markdown or HTML). HTML bodies are
            written via REST after create so Server/DC LTR markup is preserved.
        priority: Priority level (e.g., High, Medium, Low).
        assignee: Assignee username or email.
        labels: List of labels to add.
        components: List of components to add.
        epic: Epic key to attach on create (jira-cli ``--parent`` / ``-P``).
            Prefer this over ``edit_ticket(parent=…)`` for classic Epic Link.

    Returns:
        CreateTicketResult with success status and ticket info.
    """
    args: list[str] = [
        "issue",
        "create",
        "--project",
        project,
        "--type",
        issue_type,
        "--summary",
        summary,
        "--no-input",
        "--raw",
    ]

    if priority:
        args.extend(["--priority", priority])

    if assignee:
        args.extend(["--assignee", assignee])

    if labels:
        for label in labels:
            args.extend(["--label", label])

    if components:
        for component in components:
            args.extend(["--component", component])

    if epic:
        # jira-cli -P attaches the new issue to an epic on classic Server/DC.
        args.extend(["--parent", epic])

    # HTML descriptions: create without body, then PUT via REST (avoids
    # markdown conversion and empty Server/DC descriptions).
    html_description = bool(description and _looks_like_html(description))
    stdin_input: str | None = None
    if description and not html_description:
        args.extend(["--template", "-"])
        stdin_input = description

    try:
        result: CommandResult = execute_jira_command(
            args, stdin_input=stdin_input
        )

        if result.exit_code != 0:
            return CreateTicketResult(
                success=False,
                error=result.stderr or "Failed to create ticket",
            )

        output: dict[str, Any] = json.loads(result.stdout)
        ticket_key = output.get("key", "")
        ticket_url = output.get("self", "")

        if html_description and ticket_key and description:
            _update_description_via_rest(ticket_key, description)

        return CreateTicketResult(
            success=True,
            ticket_key=ticket_key,
            ticket_url=ticket_url,
        )
    except Exception as e:
        return CreateTicketResult(
            success=False,
            error=f"Failed to create ticket: {e}",
        )


_MAX_BATCH_CREATE = 50


def create_tickets(
    project: str,
    tickets: list[TicketCreateSpec | dict[str, Any]],
    epic: str | None = None,
    priority: str | None = None,
    labels: list[str] | None = None,
    stop_on_error: bool = False,
) -> CreateTicketsResult:
    """Create multiple Jira tickets in one call (sequential).

    Shared ``epic`` / ``priority`` / ``labels`` apply when a ticket omits them.
    Prefer this over many round-trips when creating epic children (e.g. 15+).

    Args:
        project: Jira project key.
        tickets: List of ticket specs (issue_type + summary required).
        epic: Default epic key for classic Epic Link (``-P``).
        priority: Default priority when a ticket omits it.
        labels: Default labels merged when a ticket omits labels.
        stop_on_error: If True, stop after the first failure.

    Returns:
        CreateTicketsResult with per-ticket results and created keys.
    """
    if not tickets:
        raise ValueError("tickets must be a non-empty list")
    if len(tickets) > _MAX_BATCH_CREATE:
        raise ValueError(
            f"At most {_MAX_BATCH_CREATE} tickets per create_tickets call"
        )

    results: list[CreateTicketResult] = []
    created_keys: list[str] = []

    for index, raw in enumerate(tickets):
        if isinstance(raw, TicketCreateSpec):
            spec = raw
        elif isinstance(raw, dict):
            try:
                spec = TicketCreateSpec.model_validate(raw)
            except Exception as e:
                fail = CreateTicketResult(
                    success=False,
                    error=f"Invalid ticket at index {index}: {e}",
                )
                results.append(fail)
                if stop_on_error:
                    break
                continue
        else:
            fail = CreateTicketResult(
                success=False,
                error=(
                    f"Invalid ticket at index {index}: "
                    "expected object with issue_type and summary"
                ),
            )
            results.append(fail)
            if stop_on_error:
                break
            continue

        ticket_epic = spec.epic if spec.epic is not None else epic
        ticket_priority = (
            spec.priority if spec.priority is not None else priority
        )
        ticket_labels = (
            spec.labels if spec.labels is not None else labels
        )

        result = create_ticket(
            project=project,
            issue_type=spec.issue_type,
            summary=spec.summary,
            description=spec.description,
            priority=ticket_priority,
            assignee=spec.assignee,
            labels=ticket_labels,
            components=spec.components,
            epic=ticket_epic,
        )
        results.append(result)
        if result.success and result.ticket_key:
            created_keys.append(result.ticket_key)
        elif stop_on_error:
            break

    failed_count = sum(1 for r in results if not r.success)
    all_ok = failed_count == 0 and len(results) == len(tickets)
    if all_ok:
        message = (
            f"Successfully created {len(created_keys)} tickets: "
            + ", ".join(created_keys)
        )
    else:
        message = (
            f"Created {len(created_keys)} of {len(tickets)} tickets "
            f"({failed_count} failed). Keys: "
            + (", ".join(created_keys) if created_keys else "(none)")
        )

    return CreateTicketsResult(
        success=all_ok,
        results=results,
        created_keys=created_keys,
        failed_count=failed_count,
        message=message,
    )


def move_ticket(ticket_key: str, status: str) -> MoveTicketResult:
    """Move a Jira ticket to a different status.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).
        status: Target status to move the ticket to.

    Returns:
        MoveTicketResult with success status and details.
    """
    # Normalize status to Jira status name (handles common statuses).
    target_status = normalize_status(status)

    # First, get current status.
    view_result: CommandResult = execute_jira_command(
        [
            "issue",
            "list",
            "--jql",
            f"key = {ticket_key}",
            "--plain",
            "--no-headers",
            "--columns",
            "status",
        ]
    )

    if view_result.exit_code != 0:
        raise ValueError(
            f"Failed to get current status for {ticket_key}: {view_result.stderr}"
        )

    # Parse the output.
    output_parts: list[str] = view_result.stdout.strip().split("\t")
    current_status = (
        output_parts[1] if len(output_parts) > 1 else output_parts[0]
    )
    current_status = current_status.strip() if current_status else "Unknown"

    # Move the ticket.
    move_result: CommandResult = execute_jira_command(
        [
            "issue",
            "move",
            ticket_key,
            target_status,
        ]
    )

    if move_result.exit_code != 0:
        raise ValueError(
            f"Failed to move ticket {ticket_key}: {move_result.stderr}"
        )

    return MoveTicketResult(
        success=True,
        ticket_key=ticket_key,
        previous_status=current_status,
        new_status=target_status,
        message=f"Successfully moved {ticket_key} from {current_status} to {target_status}",
    )


def add_comment(ticket_key: str, comment: str) -> AddCommentResult:
    """Add a comment to a Jira ticket.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).
        comment: Comment text to add.

    Returns:
        AddCommentResult with success status.
    """
    # HTML comments (LTR style used on Server/DC) must bypass jira-cli because
    # AddIssueComment always applies md.ToJiraMD() and strips tags.
    if _looks_like_html(comment):
        _add_comment_via_rest(ticket_key, comment)
        return AddCommentResult(
            success=True,
            ticket_key=ticket_key,
            message=(
                f"Successfully added HTML comment to {ticket_key} via REST "
                "(preserved markup)"
            ),
        )

    # Prefer positional body so stdin is not required; keep --no-input.
    args: list[str] = [
        "issue",
        "comment",
        "add",
        ticket_key,
        comment,
        "--no-input",
    ]
    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        raise ValueError(
            f"Failed to add comment to {ticket_key}: {result.stderr}"
        )

    return AddCommentResult(
        success=True,
        ticket_key=ticket_key,
        message=f"Successfully added comment to {ticket_key}",
    )


def update_comment(
    ticket_key: str, comment_id: str, comment: str
) -> UpdateCommentResult:
    """Update an existing comment on a Jira ticket.

    Always uses Jira REST API v2 because jira-cli has no comment-edit command.
    HTML bodies are preserved (same path as HTML ``add_comment``).

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).
        comment_id: Comment ID from ``get_ticket`` (e.g., ``10001``).
        comment: New comment body (markdown or HTML).

    Returns:
        UpdateCommentResult with success status.
    """
    if not comment_id or not str(comment_id).strip():
        raise ValueError("comment_id is required to update a comment")
    if comment is None or not str(comment).strip():
        raise ValueError("comment body must be non-empty")

    cid = str(comment_id).strip()
    _update_comment_via_rest(ticket_key, cid, comment)
    preserved = " (preserved markup)" if _looks_like_html(comment) else ""
    return UpdateCommentResult(
        success=True,
        ticket_key=ticket_key,
        comment_id=cid,
        message=(
            f"Successfully updated comment {cid} on {ticket_key} via REST"
            f"{preserved}"
        ),
    )


def delete_comment(ticket_key: str, comment_id: str) -> DeleteCommentResult:
    """Delete an existing comment from a Jira ticket.

    Always uses Jira REST API v2 because jira-cli has no comment-delete command.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).
        comment_id: Comment ID from ``get_ticket`` (e.g., ``10001``).

    Returns:
        DeleteCommentResult with success status.
    """
    if not comment_id or not str(comment_id).strip():
        raise ValueError("comment_id is required to delete a comment")

    cid = str(comment_id).strip()
    _delete_comment_via_rest(ticket_key, cid)
    return DeleteCommentResult(
        success=True,
        ticket_key=ticket_key,
        comment_id=cid,
        message=f"Successfully deleted comment {cid} from {ticket_key}",
    )


def assign_to_me(ticket_key: str) -> AssignToMeResult:
    """Assign a Jira ticket to the current user.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).

    Returns:
        AssignToMeResult with success status and assignee info.
    """
    # Get current user.
    me_result: CommandResult = execute_jira_command(["me"])
    if me_result.exit_code != 0:
        raise ValueError(f"Failed to get current user: {me_result.stderr}")

    current_user: str = me_result.stdout.strip()
    if not current_user:
        raise ValueError("Unable to determine current user")

    # Assign the ticket.
    assign_result: CommandResult = execute_jira_command(
        [
            "issue",
            "assign",
            ticket_key,
            current_user,
        ]
    )

    if assign_result.exit_code != 0:
        raise ValueError(
            f"Failed to assign ticket {ticket_key}: {assign_result.stderr}"
        )

    return AssignToMeResult(
        success=True,
        ticket_key=ticket_key,
        assignee=current_user,
        message=f"Successfully assigned {ticket_key} to {current_user}",
    )


def delete_ticket(
    ticket_key: str, cascade: bool = False
) -> DeleteTicketResult:
    """Delete a Jira ticket.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).
        cascade: If True, also delete subtasks (jira-cli ``--cascade``).

    Returns:
        DeleteTicketResult with success status.
    """
    args: list[str] = ["issue", "delete", ticket_key]
    if cascade:
        args.append("--cascade")

    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        raise ValueError(
            f"Failed to delete ticket {ticket_key}: {result.stderr}"
        )

    cascade_note = " (including subtasks)" if cascade else ""
    return DeleteTicketResult(
        success=True,
        ticket_key=ticket_key,
        cascade=cascade,
        message=f"Successfully deleted {ticket_key}{cascade_note}",
    )


def add_to_epic(epic_key: str, issue_keys: list[str]) -> AddToEpicResult:
    """Add one or more issues to an epic (classic Epic Link).

    On Jira Server/DC, Epic Link is not the issue ``parent`` field. Use this
    (or ``create_ticket(..., epic=…)``) instead of ``edit_ticket(parent=…)``.

    Args:
        epic_key: Epic issue key (e.g., NAB-53).
        issue_keys: Issue keys to assign to the epic (max 50).

    Returns:
        AddToEpicResult with success status.
    """
    if not issue_keys:
        raise ValueError("issue_keys must not be empty")

    args: list[str] = ["epic", "add", epic_key, *issue_keys]
    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        raise ValueError(
            f"Failed to add issues to epic {epic_key}: {result.stderr}"
        )

    joined = ", ".join(issue_keys)
    return AddToEpicResult(
        success=True,
        epic_key=epic_key,
        issue_keys=issue_keys,
        message=f"Successfully added {joined} to epic {epic_key}",
    )


def remove_from_epic(issue_keys: list[str]) -> RemoveFromEpicResult:
    """Remove/unassign epic from one or more issues.

    Args:
        issue_keys: Issue keys to clear epic from (max 50).

    Returns:
        RemoveFromEpicResult with success status.
    """
    if not issue_keys:
        raise ValueError("issue_keys must not be empty")

    args: list[str] = ["epic", "remove", *issue_keys]
    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        raise ValueError(
            f"Failed to remove epic from issues: {result.stderr}"
        )

    joined = ", ".join(issue_keys)
    return RemoveFromEpicResult(
        success=True,
        issue_keys=issue_keys,
        message=f"Successfully removed epic from {joined}",
    )


def link_issues(
    inward_key: str,
    outward_key: str,
    link_type: str,
) -> LinkIssuesResult:
    """Link two issues with a Jira link type.

    Args:
        inward_key: Source issue key (e.g., Task).
        outward_key: Target issue key (e.g., Story).
        link_type: Relationship name (e.g., Relates, Blocks, Duplicate).

    Returns:
        LinkIssuesResult with success status.
    """
    args: list[str] = [
        "issue",
        "link",
        inward_key,
        outward_key,
        link_type,
    ]
    result: CommandResult = execute_jira_command(args)
    if result.exit_code != 0:
        raise ValueError(
            f"Failed to link {inward_key} -> {outward_key} "
            f"({link_type}): {result.stderr}"
        )
    return LinkIssuesResult(
        success=True,
        inward_key=inward_key,
        outward_key=outward_key,
        link_type=link_type,
        message=(
            f"Successfully linked {inward_key} to {outward_key} "
            f"as '{link_type}'"
        ),
    )


def list_transitions(ticket_key: str) -> ListTransitionsResult:
    """List available workflow transitions for a ticket via REST.

    Args:
        ticket_key: Jira ticket key.

    Returns:
        ListTransitionsResult with transition id/name/to status.
    """
    data = _jira_rest_json(
        "GET", f"/rest/api/2/issue/{ticket_key}/transitions"
    )
    transitions: list[TransitionInfo] = []
    for item in (data or {}).get("transitions", []):
        to_status = None
        to_field = item.get("to") or {}
        if isinstance(to_field, dict):
            to_status = to_field.get("name")
        transitions.append(
            TransitionInfo(
                id=str(item.get("id", "")),
                name=str(item.get("name", "")),
                to_status=to_status,
            )
        )
    return ListTransitionsResult(
        ticket_key=ticket_key, transitions=transitions
    )


def health_check() -> HealthCheckResult:
    """Check jira-cli version, auth, and server connectivity.

    Warns when jira-cli is older than v1.6.0 (required for create --raw).
    """
    from src.tools.jira_executor import get_jira_cli_path

    warnings: list[str] = []
    cli_path = get_jira_cli_path()
    version_str: str | None = None
    user: str | None = None
    server = _resolve_jira_server()

    ver_result = execute_jira_command(["version"])
    if ver_result.exit_code == 0:
        version_str = (ver_result.stdout or ver_result.stderr or "").strip()
        # Example: (Version="v1.7.0+dirty", ...)
        match = re.search(r'Version="([^"]+)"', version_str)
        if match:
            raw_ver = match.group(1).lstrip("v")
            # Compare major.minor.patch prefix
            parts = []
            for piece in raw_ver.split("+")[0].split("."):
                num = "".join(ch for ch in piece if ch.isdigit())
                if num:
                    parts.append(int(num))
            while len(parts) < 3:
                parts.append(0)
            if tuple(parts[:3]) < (1, 6, 0):
                warnings.append(
                    f"jira-cli {raw_ver} < 1.6.0: MCP create_ticket --raw "
                    "will fail. Upgrade to >= 1.6.0 (team: v1.7.0 candidate)."
                )
    else:
        warnings.append(
            f"Could not read jira-cli version: {ver_result.stderr}"
        )

    me_result = execute_jira_command(["me"])
    if me_result.exit_code == 0:
        user = me_result.stdout.strip() or None
    else:
        warnings.append(f"jira-cli me failed: {me_result.stderr}")

    if not server:
        warnings.append(
            "Jira server URL not resolved; set JIRA_SERVER for HTML REST paths"
        )

    hard_fail = any(
        "< 1.6.0" in w or "Could not read" in w or "me failed" in w
        for w in warnings
    )
    ok = not hard_fail

    return HealthCheckResult(
        ok=ok,
        jira_cli_version=version_str,
        jira_cli_path=cli_path,
        server=server,
        current_user=user,
        warnings=warnings,
        message=(
            "Jira MCP health OK"
            if ok
            else "Jira MCP health check reported problems"
        ),
    )


def open_ticket_in_browser(ticket_key: str) -> str:
    """Open a Jira ticket in the default web browser.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).

    Returns:
        Success message.
    """
    result: CommandResult = execute_jira_command(["open", ticket_key])

    if result.exit_code != 0:
        raise ValueError(
            f"Failed to open ticket {ticket_key} in browser: {result.stderr}"
        )

    return f"Successfully opened ticket {ticket_key} in browser"


def update_ticket_description(
    ticket_key: str, description: str
) -> UpdateDescriptionResult:
    """Update the description of a Jira ticket.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).
        description: New description content for the ticket. HTML bodies use
            REST so Server/DC LTR markup is preserved reliably.

    Returns:
        UpdateDescriptionResult with success status.
    """
    if _looks_like_html(description):
        _update_description_via_rest(ticket_key, description)
        return UpdateDescriptionResult(
            success=True,
            ticket_key=ticket_key,
            message=(
                f"Successfully updated HTML description for {ticket_key} "
                "via REST"
            ),
        )

    args: list[str] = ["issue", "edit", ticket_key, "--no-input"]
    result: CommandResult = execute_jira_command(args, stdin_input=description)

    if result.exit_code != 0:
        raise ValueError(
            f"Failed to update ticket {ticket_key}: {result.stderr}"
        )

    return UpdateDescriptionResult(
        success=True,
        ticket_key=ticket_key,
        message=f"Successfully updated description for {ticket_key}",
    )


def list_sprints(
    board_id: int,
    state: str | None = None,
    limit: int = 20,
) -> ListSprintsResult:
    """List sprints from a Jira board.

    Args:
        board_id: Jira board ID to list sprints from.
        state: Filter sprints by state (active, future, closed).
        limit: Maximum number of sprints to return.

    Returns:
        ListSprintsResult with list of sprints.
    """
    # Note: jira-cli doesn't support --board flag. It uses the configured project.
    # The board_id parameter is kept for API compatibility but is currently unused.
    _ = board_id  # Suppress unused variable warning.
    args: list[str] = [
        "sprint",
        "list",
        "--table",
        "--plain",
        "--no-headers",
        "--columns",
        "id,name,start,end,state",
    ]

    if state:
        args.extend(["--state", state])

    if limit > 0:
        args.extend(["--paginate", f"0:{limit}"])

    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        # Check if it's just "no sprints found" which is not an error.
        if (
            "No result found" in result.stderr
            or "no sprints" in result.stderr.lower()
        ):
            return ListSprintsResult(sprints=[])
        raise ValueError(f"Failed to list sprints: {result.stderr}")

    # Parse the plain text output.
    lines = [line for line in result.stdout.strip().split("\n") if line.strip()]

    sprints: list[Sprint] = []
    for line in lines:
        columns = [col.strip() for col in line.split("\t") if col.strip()]

        # Columns: id, name, start, end, state.
        if len(columns) >= 3:
            sprints.append(
                Sprint(
                    id=int(columns[0]),
                    name=columns[1],
                    start_date=columns[2] if len(columns) > 2 else None,
                    end_date=columns[3] if len(columns) > 3 else None,
                    state=columns[4] if len(columns) > 4 else "unknown",
                )
            )

    return ListSprintsResult(sprints=sprints)


def add_to_sprint(ticket_key: str, sprint_id: int) -> AddToSprintResult:
    """Add a Jira ticket to a sprint.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).
        sprint_id: Sprint ID to add the ticket to.

    Returns:
        AddToSprintResult with success status.
    """
    args: list[str] = ["sprint", "add", str(sprint_id), ticket_key]

    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        raise ValueError(
            f"Failed to add {ticket_key} to sprint {sprint_id}: {result.stderr}"
        )

    return AddToSprintResult(
        success=True,
        ticket_key=ticket_key,
        sprint_id=sprint_id,
        message=f"Successfully added {ticket_key} to sprint {sprint_id}",
    )


def remove_from_sprint(ticket_key: str) -> RemoveFromSprintResult:
    """Remove a Jira ticket from its current sprint.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).

    Returns:
        RemoveFromSprintResult with success status.
    """
    # To remove from sprint, we edit the issue and set sprint to empty.
    args: list[str] = [
        "issue",
        "edit",
        ticket_key,
        "--custom",
        "sprint=",
        "--no-input",
    ]

    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        raise ValueError(
            f"Failed to remove {ticket_key} from sprint: {result.stderr}"
        )

    return RemoveFromSprintResult(
        success=True,
        ticket_key=ticket_key,
        message=f"Successfully removed {ticket_key} from its sprint",
    )


def edit_ticket(
    ticket_key: str,
    summary: str | None = None,
    priority: str | None = None,
    assignee: str | None = None,
    labels: list[str] | None = None,
    add_labels: list[str] | None = None,
    remove_labels: list[str] | None = None,
    components: list[str] | None = None,
    fix_versions: list[str] | None = None,
    parent: str | None = None,
    custom_fields: dict[str, str] | None = None,
) -> EditTicketResult:
    """Edit fields on a Jira ticket.

    Args:
        ticket_key: Jira ticket key (e.g., PROJ-123).
        summary: New summary/title for the ticket.
        priority: New priority level (e.g., High, Medium, Low).
        assignee: New assignee username or email (use empty string to unassign).
        labels: Labels to set on the ticket (replaces existing labels).
        add_labels: Labels to add to the ticket.
        remove_labels: Labels to remove from the ticket.
        components: Components to set on the ticket.
        fix_versions: Fix versions to set on the ticket.
        parent: Parent issue key (for subtasks/child issues).
        custom_fields: Custom fields to set (key-value pairs).

    Returns:
        EditTicketResult with success status and list of updated fields.
    """
    args: list[str] = ["issue", "edit", ticket_key, "--no-input"]
    updated_fields: list[str] = []

    if summary:
        args.extend(["--summary", summary])
        updated_fields.append("summary")

    if priority:
        args.extend(["--priority", priority])
        updated_fields.append("priority")

    if assignee is not None:
        if assignee == "":
            # Unassign by setting to "x" (jira-cli convention).
            args.extend(["--assignee", "x"])
        else:
            args.extend(["--assignee", assignee])
        updated_fields.append("assignee")

    # Handle labels.
    if labels:
        for label in labels:
            args.extend(["--label", label])
        updated_fields.append("labels")

    if add_labels:
        # jira-cli --label APPENDS. There is no "+" add prefix; a leading "+"
        # becomes part of the label name. Removal uses a leading "-".
        # See: jira issue edit --help ("Append labels" / "--label -urgent")
        for label in add_labels:
            args.extend(["--label", label])
        updated_fields.append("labels (added)")

    if remove_labels:
        for label in remove_labels:
            args.extend(["--label", f"-{label}"])
        updated_fields.append("labels (removed)")

    # Handle components.
    if components:
        for component in components:
            args.extend(["--component", component])
        updated_fields.append("components")

    # Handle fix versions.
    if fix_versions:
        for version in fix_versions:
            args.extend(["--fix-version", version])
        updated_fields.append("fix_versions")

    # Handle parent issue.
    if parent:
        args.extend(["--parent", parent])
        updated_fields.append("parent")

    # Handle custom fields.
    if custom_fields:
        for key, value in custom_fields.items():
            args.extend(["--custom", f"{key}={value}"])
            updated_fields.append(f"custom:{key}")

    # Check if any fields were specified.
    if not updated_fields:
        return EditTicketResult(
            success=False,
            ticket_key=ticket_key,
            message="No fields specified to update",
            updated_fields=[],
        )

    result: CommandResult = execute_jira_command(args)

    if result.exit_code != 0:
        raise ValueError(f"Failed to edit ticket {ticket_key}: {result.stderr}")

    return EditTicketResult(
        success=True,
        ticket_key=ticket_key,
        message=f"Successfully updated {ticket_key}: {', '.join(updated_fields)}",
        updated_fields=updated_fields,
    )
