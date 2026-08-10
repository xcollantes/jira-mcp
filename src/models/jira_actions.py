"""Models for Jira objects."""

from pydantic import BaseModel


class CreateTicketResult(BaseModel):
    """Result of creating a ticket."""

    success: bool
    ticket_key: str | None = None
    ticket_url: str | None = None
    error: str | None = None


class TicketCreateSpec(BaseModel):
    """One ticket to create in a batch."""

    issue_type: str
    summary: str
    description: str | None = None
    priority: str | None = None
    assignee: str | None = None
    labels: list[str] | None = None
    components: list[str] | None = None
    epic: str | None = None


class CreateTicketsResult(BaseModel):
    """Result of creating multiple tickets."""

    success: bool
    results: list[CreateTicketResult]
    created_keys: list[str]
    failed_count: int
    message: str


class MoveTicketResult(BaseModel):
    """Result of moving a ticket."""

    success: bool
    ticket_key: str
    previous_status: str
    new_status: str
    message: str


class AddCommentResult(BaseModel):
    """Result of adding a comment."""

    success: bool
    ticket_key: str
    message: str


class UpdateCommentResult(BaseModel):
    """Result of updating a comment."""

    success: bool
    ticket_key: str
    comment_id: str
    message: str


class DeleteCommentResult(BaseModel):
    """Result of deleting a comment."""

    success: bool
    ticket_key: str
    comment_id: str
    message: str


class AssignToMeResult(BaseModel):
    """Result of assigning ticket to current user."""

    success: bool
    ticket_key: str
    assignee: str
    message: str


class UpdateDescriptionResult(BaseModel):
    """Result of updating ticket description."""

    success: bool
    ticket_key: str
    message: str


class Sprint(BaseModel):
    """Jira sprint information."""

    id: int
    name: str
    state: str
    start_date: str | None = None
    end_date: str | None = None
    goal: str | None = None


class ListSprintsResult(BaseModel):
    """Result of listing sprints."""

    sprints: list[Sprint]


class AddToSprintResult(BaseModel):
    """Result of adding ticket to sprint."""

    success: bool
    ticket_key: str
    sprint_id: int
    message: str


class RemoveFromSprintResult(BaseModel):
    """Result of removing ticket from sprint."""

    success: bool
    ticket_key: str
    message: str


class EditTicketResult(BaseModel):
    """Result of editing ticket fields."""

    success: bool
    ticket_key: str
    message: str
    updated_fields: list[str]


class DeleteTicketResult(BaseModel):
    """Result of deleting a ticket."""

    success: bool
    ticket_key: str
    message: str
    cascade: bool = False


class AddToEpicResult(BaseModel):
    """Result of adding issues to an epic."""

    success: bool
    epic_key: str
    issue_keys: list[str]
    message: str


class RemoveFromEpicResult(BaseModel):
    """Result of removing issues from their epic."""

    success: bool
    issue_keys: list[str]
    message: str


class LinkIssuesResult(BaseModel):
    """Result of linking two issues."""

    success: bool
    inward_key: str
    outward_key: str
    link_type: str
    message: str


class TransitionInfo(BaseModel):
    """A single available workflow transition."""

    id: str
    name: str
    to_status: str | None = None


class ListTransitionsResult(BaseModel):
    """Result of listing transitions for a ticket."""

    ticket_key: str
    transitions: list[TransitionInfo]


class HealthCheckResult(BaseModel):
    """Result of jira-mcp / jira-cli health check."""

    ok: bool
    jira_cli_version: str | None = None
    jira_cli_path: str | None = None
    server: str | None = None
    current_user: str | None = None
    warnings: list[str] = []
    message: str
