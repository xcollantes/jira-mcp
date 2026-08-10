"""Main entry point for the Jira MCP server.

Point your LLM client to this file to use the MCP server.
"""

import argparse
import logging
import os
import sys
import textwrap
from typing import Annotated

import dotenv
from mcp.server.fastmcp import FastMCP

from src.__version__ import __version__
from src.tools.tool_utils import (
    JiraTicket,
    add_comment,
    add_to_epic,
    add_to_sprint,
    assign_to_me,
    create_ticket,
    create_tickets,
    delete_comment,
    delete_ticket,
    edit_ticket,
    get_ticket,
    health_check,
    link_issues,
    list_sprints,
    list_tickets,
    list_transitions,
    move_ticket,
    open_ticket_in_browser,
    remove_from_epic,
    remove_from_sprint,
    update_comment,
    update_ticket_description,
)

dotenv.load_dotenv()


if not os.getenv("JIRA_API_TOKEN") or not os.getenv("JIRA_AUTH_TYPE"):
    raise ValueError(
        "JIRA_API_TOKEN and JIRA_AUTH_TYPE must be set for `jira-cli`, the dependent tool this MCP server uses. See README.md for instructions to setup your Jira API key and authentication type."
    )

logger: logging.Logger = logging.getLogger(__name__)

# Create the MCP server instance.
mcp: FastMCP = FastMCP("Jira MCP")


def setup_logging(debug: bool = False) -> None:
    """Configure logging for the MCP server."""
    level: int = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="[%(asctime)s]%(filename)s:%(levelname)s: %(message)s",
        # Use stderr to avoid corrupting stdout (used for MCP protocol).
        # https://modelcontextprotocol.io/docs/develop/build-server#logging-in-mcp-servers
        stream=sys.stderr,
    )


@mcp.tool(
    name="list_tickets",
    title="Search and list Jira tickets with filters.",
    description="List Jira tickets with optional filters. Supports JQL queries, semantic filters (assigned to me, unassigned, by status, by project), date filters (created/updated recently), and sorting options.",
)
def list_tickets_tool(
    jql: Annotated[
        str | None,
        "Raw JQL query (advanced users only). Overrides other filters if provided. Do not put ORDER BY in JQL — use order_by/order_direction (ORDER BY in JQL is stripped automatically).",
    ] = None,
    limit: Annotated[
        int, "Maximum number of tickets to return (default 20)."
    ] = 20,
    assigned_to_me: Annotated[
        bool | None, "Show only tickets assigned to me."
    ] = None,
    unassigned: Annotated[bool | None, "Show only unassigned tickets."] = None,
    status: Annotated[
        str | None,
        "Filter by status. Common values: Open, In Progress, Done, Closed. Your Jira may have custom statuses.",
    ] = None,
    project: Annotated[
        str | None, "Filter by project key (e.g., 'PROJ')."
    ] = None,
    created_recently: Annotated[
        bool | None, "Show tickets created in the last 7 days."
    ] = None,
    updated_recently: Annotated[
        bool | None, "Show tickets updated in the last 7 days."
    ] = None,
    order_by: Annotated[
        str | None, "Sort tickets by field (created, updated, priority)."
    ] = None,
    order_direction: Annotated[
        str | None, "Sort direction (asc, desc)."
    ] = None,
) -> str:
    """Search and list Jira tickets with filters."""
    try:
        tickets: list[JiraTicket] = list_tickets(
            jql=jql,
            limit=limit,
            assigned_to_me=assigned_to_me,
            unassigned=unassigned,
            status=status,
            project=project,
            created_recently=created_recently,
            updated_recently=updated_recently,
            order_by=order_by,
            order_direction=order_direction,
        )

        if not tickets:
            return "No tickets found."

        ticket_list: list[str] = []
        for t in tickets:
            assignee_str = f" | Assignee: {t.assignee}" if t.assignee else ""
            ticket_list.append(
                f"{t.key}: {t.summary}\n  Status: {t.status} | Priority: {t.priority} | Type: {t.type}{assignee_str}"
            )

        return "\n\n".join(ticket_list)

    except Exception as e:
        logger.error("Error listing tickets: %s", e)
        return f"Error listing tickets: {e}"


@mcp.tool(
    name="get_ticket",
    title="Get detailed information about a specific Jira ticket.",
    description="Retrieve detailed information about a Jira ticket including summary, status, priority, type, assignee, reporter, dates, description, and comments.",
)
def get_ticket_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
    comments: Annotated[int, "Number of comments to include (default 5)."] = 5,
) -> str:
    """Get detailed information about a specific Jira ticket."""
    try:
        ticket = get_ticket(ticket_key, comments)

        comments_text = "No comments"
        if ticket.comments:
            comments_text = "\n\n".join(
                (
                    f"- **{c.author}** ({c.created})"
                    + (f" [id={c.id}]" if c.id else "")
                    + f":\n  {c.body}"
                )
                for c in ticket.comments
            )

        return textwrap.dedent(
            f"""**{ticket.key}: {ticket.summary}**

            **Details:**
            - Status: {ticket.status}
            - Priority: {ticket.priority}
            - Type: {ticket.type}
            - Assignee: {ticket.assignee or "Unassigned"}
            - Reporter: {ticket.reporter or "Unknown"}
            - Created: {ticket.created}
            - Updated: {ticket.updated}

            **Description:**
            {ticket.description or "No description provided"}

            **Comments ({len(ticket.comments)}):**
            {comments_text}"""
        )

    except Exception as e:
        logger.error("Error getting ticket %s: %s", ticket_key, e)
        return f"Error getting ticket {ticket_key}: {e}"


@mcp.tool(
    name="create_ticket",
    title="Create a new Jira ticket.",
    description="Create a new Jira ticket with project, type, summary, and optional description, priority, assignee, labels, components, and epic (classic Epic Link via jira-cli -P).",
)
def create_ticket_tool(
    project: Annotated[str, "Jira project key (e.g., PROJ)."],
    issue_type: Annotated[str, "Issue type (e.g., Bug, Story, Task)."],
    summary: Annotated[str, "Issue summary/title."],
    description: Annotated[
        str | None,
        "Issue description (markdown or HTML). HTML/LTR is written via REST.",
    ] = None,
    priority: Annotated[
        str | None, "Priority level (e.g., High, Medium, Low)."
    ] = None,
    assignee: Annotated[str | None, "Assignee username or email."] = None,
    labels: Annotated[list[str] | None, "List of labels to add."] = None,
    components: Annotated[
        list[str] | None, "List of components to add."
    ] = None,
    epic: Annotated[
        str | None,
        "Epic key to attach on create (e.g., NAB-53). Use this for classic Epic Link; do not use edit_ticket parent.",
    ] = None,
) -> str:
    """Create a new Jira ticket."""
    try:
        result = create_ticket(
            project=project,
            issue_type=issue_type,
            summary=summary,
            description=description,
            priority=priority,
            assignee=assignee,
            labels=labels,
            components=components,
            epic=epic,
        )

        if not result.success:
            return f"Failed to create ticket: {result.error}"

        return f"Successfully created ticket {result.ticket_key}\nURL: {result.ticket_url}"

    except Exception as e:
        logger.error("Error creating ticket: %s", e)
        return f"Error creating ticket: {e}"


@mcp.tool(
    name="create_tickets",
    title="Create multiple Jira tickets in one call.",
    description=(
        "Batch-create tickets (max 50). Each item needs issue_type and summary; "
        "optional description, priority, assignee, labels, components, epic. "
        "Shared epic/priority/labels apply when an item omits them. Replaces "
        "many create_ticket round-trips (e.g. epic children)."
    ),
)
def create_tickets_tool(
    project: Annotated[str, "Jira project key (e.g., PROJ)."],
    tickets: Annotated[
        list[dict],
        (
            "List of ticket objects. Required keys: issue_type, summary. "
            "Optional: description, priority, assignee, labels, components, epic."
        ),
    ],
    epic: Annotated[
        str | None,
        "Default epic key for all tickets missing their own epic (e.g., NAB-53).",
    ] = None,
    priority: Annotated[
        str | None,
        "Default priority when a ticket omits priority.",
    ] = None,
    labels: Annotated[
        list[str] | None,
        "Default labels when a ticket omits labels.",
    ] = None,
    stop_on_error: Annotated[
        bool,
        "If true, stop after the first failure (default false; continue and report).",
    ] = False,
) -> str:
    """Create multiple Jira tickets."""
    try:
        result = create_tickets(
            project=project,
            tickets=tickets,
            epic=epic,
            priority=priority,
            labels=labels,
            stop_on_error=stop_on_error,
        )
        lines = [result.message]
        for i, item in enumerate(result.results):
            if item.success:
                lines.append(f"  [{i}] OK {item.ticket_key}")
            else:
                lines.append(f"  [{i}] FAIL {item.error}")
        return "\n".join(lines)

    except Exception as e:
        logger.error("Error creating tickets: %s", e)
        return f"Error creating tickets: {e}"


@mcp.tool(
    name="move_ticket",
    title="Move a Jira ticket to a different status.",
    description="Move a Jira ticket to a different status. The available statuses depend on your Jira project's workflow configuration.",
)
def move_ticket_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
    status: Annotated[
        str,
        "Target status. Common values: Open, In Progress, Done, Closed. Your Jira may have custom statuses.",
    ],
) -> str:
    """Move a Jira ticket to a different status."""
    try:
        result = move_ticket(ticket_key, status)
        return result.message

    except Exception as e:
        logger.error("Error moving ticket %s: %s", ticket_key, e)
        return f"Error moving ticket {ticket_key}: {e}"


@mcp.tool(
    name="add_comment",
    title="Add a comment to a Jira ticket.",
    description="Add a comment to an existing Jira ticket. The comment text supports multi-line content.",
)
def add_comment_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
    comment: Annotated[str, "Comment text to add to the ticket."],
) -> str:
    """Add a comment to a Jira ticket."""
    try:
        result = add_comment(ticket_key, comment)
        return result.message

    except Exception as e:
        logger.error("Error adding comment to %s: %s", ticket_key, e)
        return f"Error adding comment to {ticket_key}: {e}"


@mcp.tool(
    name="update_comment",
    title="Update an existing Jira comment.",
    description=(
        "Replace the body of an existing comment. Requires comment_id from "
        "get_ticket. Uses Jira REST (jira-cli has no comment edit). HTML/LTR "
        "markup is preserved."
    ),
)
def update_comment_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
    comment_id: Annotated[
        str,
        "Comment ID from get_ticket (shown as [id=...]).",
    ],
    comment: Annotated[str, "New comment body (markdown or HTML)."],
) -> str:
    """Update an existing comment on a Jira ticket."""
    try:
        result = update_comment(ticket_key, comment_id, comment)
        return result.message

    except Exception as e:
        logger.error(
            "Error updating comment %s on %s: %s", comment_id, ticket_key, e
        )
        return f"Error updating comment {comment_id} on {ticket_key}: {e}"


@mcp.tool(
    name="delete_comment",
    title="Delete a Jira comment.",
    description=(
        "Permanently delete a comment from a ticket. Requires comment_id from "
        "get_ticket. Uses Jira REST (jira-cli has no comment delete). Cannot "
        "be undone."
    ),
)
def delete_comment_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
    comment_id: Annotated[
        str,
        "Comment ID from get_ticket (shown as [id=...]).",
    ],
) -> str:
    """Delete a comment from a Jira ticket."""
    try:
        result = delete_comment(ticket_key, comment_id)
        return result.message

    except Exception as e:
        logger.error(
            "Error deleting comment %s from %s: %s", comment_id, ticket_key, e
        )
        return f"Error deleting comment {comment_id} from {ticket_key}: {e}"


@mcp.tool(
    name="assign_to_me",
    title="Assign a Jira ticket to the current user.",
    description="Assign a Jira ticket to yourself (the currently authenticated user).",
)
def assign_to_me_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
) -> str:
    """Assign a Jira ticket to the current user."""
    try:
        result = assign_to_me(ticket_key)
        return result.message

    except Exception as e:
        logger.error("Error assigning ticket %s: %s", ticket_key, e)
        return f"Error assigning ticket {ticket_key}: {e}"


@mcp.tool(
    name="delete_ticket",
    title="Delete a Jira ticket.",
    description="Permanently delete a Jira ticket. Optionally cascade-delete subtasks. This cannot be undone.",
)
def delete_ticket_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
    cascade: Annotated[
        bool,
        "If true, also delete subtasks (jira-cli --cascade). Default false.",
    ] = False,
) -> str:
    """Delete a Jira ticket."""
    try:
        result = delete_ticket(ticket_key, cascade=cascade)
        return result.message

    except Exception as e:
        logger.error("Error deleting ticket %s: %s", ticket_key, e)
        return f"Error deleting ticket {ticket_key}: {e}"


@mcp.tool(
    name="add_to_epic",
    title="Add issues to an epic (classic Epic Link).",
    description="Assign one or more issues to an epic using jira-cli `epic add`. On Jira Server/DC, use this instead of edit_ticket(parent=…) or customfield Epic Link edits.",
)
def add_to_epic_tool(
    epic_key: Annotated[str, "Epic issue key (e.g., NAB-53)."],
    issue_keys: Annotated[
        list[str],
        "Issue keys to add to the epic (e.g., ['NAB-54', 'NAB-55']). Max 50.",
    ],
) -> str:
    """Add issues to an epic."""
    try:
        result = add_to_epic(epic_key, issue_keys)
        return result.message
    except Exception as e:
        logger.error("Error adding issues to epic %s: %s", epic_key, e)
        return f"Error adding issues to epic {epic_key}: {e}"


@mcp.tool(
    name="remove_from_epic",
    title="Remove epic assignment from issues.",
    description="Unassign epic from one or more issues using jira-cli `epic remove`.",
)
def remove_from_epic_tool(
    issue_keys: Annotated[
        list[str],
        "Issue keys to clear epic from (e.g., ['NAB-54']). Max 50.",
    ],
) -> str:
    """Remove epic from issues."""
    try:
        result = remove_from_epic(issue_keys)
        return result.message
    except Exception as e:
        logger.error("Error removing epic from issues: %s", e)
        return f"Error removing epic from issues: {e}"


@mcp.tool(
    name="link_issues",
    title="Link two Jira issues.",
    description="Create an issue link (e.g. Relates, Blocks, Duplicate) via jira-cli `issue link`. Use for Task↔Story relationships when board requires links.",
)
def link_issues_tool(
    inward_key: Annotated[
        str, "Source issue key (e.g., Task NAB-60)."
    ],
    outward_key: Annotated[
        str, "Target issue key (e.g., Story NAB-54)."
    ],
    link_type: Annotated[
        str,
        "Link type name as configured in Jira (e.g., Relates, Blocks, Duplicate).",
    ] = "Relates",
) -> str:
    """Link two issues."""
    try:
        result = link_issues(inward_key, outward_key, link_type)
        return result.message
    except Exception as e:
        logger.error(
            "Error linking %s -> %s (%s): %s",
            inward_key,
            outward_key,
            link_type,
            e,
        )
        return f"Error linking issues: {e}"


@mcp.tool(
    name="list_transitions",
    title="List available workflow transitions for a ticket.",
    description="List valid transitions (id, name, destination status) before calling move_ticket. Transition name may differ from status name.",
)
def list_transitions_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
) -> str:
    """List transitions for a ticket."""
    try:
        result = list_transitions(ticket_key)
        if not result.transitions:
            return f"No transitions available for {ticket_key}."
        lines = [
            f"- {t.name} (id={t.id}"
            + (f", to={t.to_status}" if t.to_status else "")
            + ")"
            for t in result.transitions
        ]
        return f"Transitions for {ticket_key}:\n" + "\n".join(lines)
    except Exception as e:
        logger.error("Error listing transitions for %s: %s", ticket_key, e)
        return f"Error listing transitions for {ticket_key}: {e}"


@mcp.tool(
    name="health_check",
    title="Check jira-mcp / jira-cli health.",
    description="Report jira-cli version/path, server URL, current user, and warn if jira-cli < 1.6.0 (required for create_ticket --raw).",
)
def health_check_tool() -> str:
    """Run Jira MCP health check."""
    try:
        result = health_check()
        lines = [
            result.message,
            f"ok: {result.ok}",
            f"jira-cli: {result.jira_cli_version or 'unknown'}",
            f"path: {result.jira_cli_path or 'unknown'}",
            f"server: {result.server or 'unknown'}",
            f"user: {result.current_user or 'unknown'}",
        ]
        if result.warnings:
            lines.append("warnings:")
            lines.extend(f"- {w}" for w in result.warnings)
        return "\n".join(lines)
    except Exception as e:
        logger.error("Error running health check: %s", e)
        return f"Error running health check: {e}"


@mcp.tool(
    name="open_ticket_in_browser",
    title="Open a Jira ticket in the default web browser.",
    description="Open a Jira ticket in your default web browser for viewing in the Jira web interface.",
)
def open_ticket_in_browser_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
) -> str:
    """Open a Jira ticket in the default web browser."""
    try:
        return open_ticket_in_browser(ticket_key)

    except Exception as e:
        logger.error("Error opening ticket %s in browser: %s", ticket_key, e)
        return f"Error opening ticket {ticket_key} in browser: {e}"


@mcp.tool(
    name="update_ticket_description",
    title="Update the description of a Jira ticket.",
    description="Update the description of an existing Jira ticket. The description supports multi-line content and markdown formatting.",
)
def update_ticket_description_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
    description: Annotated[str, "New description content for the ticket."],
) -> str:
    """Update the description of a Jira ticket."""
    try:
        result = update_ticket_description(ticket_key, description)
        return result.message

    except Exception as e:
        logger.error("Error updating description for %s: %s", ticket_key, e)
        return f"Error updating description for {ticket_key}: {e}"


@mcp.tool(
    name="list_sprints",
    title="List sprints from a Jira board.",
    description="List all sprints from a Jira board. Can filter by sprint state (active, future, closed).",
)
def list_sprints_tool(
    board_id: Annotated[int, "Jira board ID to list sprints from."],
    state: Annotated[
        str | None,
        "Filter sprints by state (active, future, closed).",
    ] = None,
    limit: Annotated[
        int, "Maximum number of sprints to return (default 20)."
    ] = 20,
) -> str:
    """List sprints from a Jira board."""
    try:
        result = list_sprints(board_id=board_id, state=state, limit=limit)

        if not result.sprints:
            return "No sprints found."

        sprint_list: list[str] = []
        for s in result.sprints:
            date_info = ""
            if s.start_date:
                date_info += f" | Start: {s.start_date}"
            if s.end_date:
                date_info += f" | End: {s.end_date}"
            sprint_list.append(
                f"Sprint {s.id}: {s.name}\n  State: {s.state}{date_info}"
            )

        return "\n\n".join(sprint_list)

    except Exception as e:
        logger.error("Error listing sprints for board %d: %s", board_id, e)
        return f"Error listing sprints: {e}"


@mcp.tool(
    name="add_to_sprint",
    title="Add a Jira ticket to a sprint.",
    description="Add a Jira ticket to a specific sprint by sprint ID. Use list_sprints to find available sprint IDs.",
)
def add_to_sprint_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
    sprint_id: Annotated[int, "Sprint ID to add the ticket to."],
) -> str:
    """Add a Jira ticket to a sprint."""
    try:
        result = add_to_sprint(ticket_key, sprint_id)
        return result.message

    except Exception as e:
        logger.error(
            "Error adding %s to sprint %d: %s", ticket_key, sprint_id, e
        )
        return f"Error adding {ticket_key} to sprint: {e}"


@mcp.tool(
    name="remove_from_sprint",
    title="Remove a Jira ticket from its current sprint.",
    description="Remove a Jira ticket from its current sprint. The ticket will be moved to the backlog.",
)
def remove_from_sprint_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
) -> str:
    """Remove a Jira ticket from its current sprint."""
    try:
        result = remove_from_sprint(ticket_key)
        return result.message

    except Exception as e:
        logger.error("Error removing %s from sprint: %s", ticket_key, e)
        return f"Error removing {ticket_key} from sprint: {e}"


@mcp.tool(
    name="edit_ticket",
    title="Edit fields on a Jira ticket.",
    description="Edit various fields on a Jira ticket including summary, priority, assignee, labels, components, fix versions, parent, and custom fields.",
)
def edit_ticket_tool(
    ticket_key: Annotated[str, "Jira ticket key (e.g., PROJ-123)."],
    summary: Annotated[str | None, "New summary/title for the ticket."] = None,
    priority: Annotated[
        str | None, "New priority level (e.g., High, Medium, Low)."
    ] = None,
    assignee: Annotated[
        str | None,
        "New assignee username or email (use empty string to unassign).",
    ] = None,
    labels: Annotated[
        list[str] | None,
        "Labels to set on the ticket (replaces existing labels).",
    ] = None,
    add_labels: Annotated[
        list[str] | None, "Labels to add to the ticket."
    ] = None,
    remove_labels: Annotated[
        list[str] | None, "Labels to remove from the ticket."
    ] = None,
    components: Annotated[
        list[str] | None, "Components to set on the ticket."
    ] = None,
    fix_versions: Annotated[
        list[str] | None, "Fix versions to set on the ticket."
    ] = None,
    parent: Annotated[
        str | None,
        "Parent issue key for subtasks only. On classic Server/DC this does NOT set Epic Link — use add_to_epic or create_ticket(epic=) instead.",
    ] = None,
    custom_fields: Annotated[
        dict[str, str] | None, "Custom fields to set (key-value pairs)."
    ] = None,
) -> str:
    """Edit fields on a Jira ticket."""
    try:
        result = edit_ticket(
            ticket_key=ticket_key,
            summary=summary,
            priority=priority,
            assignee=assignee,
            labels=labels,
            add_labels=add_labels,
            remove_labels=remove_labels,
            components=components,
            fix_versions=fix_versions,
            parent=parent,
            custom_fields=custom_fields,
        )
        return result.message

    except Exception as e:
        logger.error("Error editing ticket %s: %s", ticket_key, e)
        return f"Error editing ticket {ticket_key}: {e}"


def main() -> None:
    """Main entry point for the MCP server."""
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        prog="jira-mcp",
        description="Jira MCP Server: Provides Jira tools for LLM clients via jira-cli.",
    )
    parser.add_argument(
        "--debug", action="store_true", help="Enable debug logging."
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Show the version and exit.",
    )

    args: argparse.Namespace = parser.parse_args()

    setup_logging(args.debug)
    logger.debug("Logging is DEBUG: %s", args.debug)

    logger.info("Starting Jira MCP server...")
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
