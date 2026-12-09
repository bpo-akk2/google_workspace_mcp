"""
Google Chat MCP Tools

Space management for Google Chat: create a named space with members, add
members to an existing space and update a space's name, description or
guidelines. Reading and sending messages is left to the official Google Chat
MCP server (chatmcp.googleapis.com), which already covers it.

All calls run with user authentication, so the space is created by, and
managed by, the signed-in person.
"""

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional

from googleapiclient.errors import HttpError  # type: ignore
from mcp import Resource

from auth.service_decorator import require_google_service
from core.server import server
from core.utils import UserInputError, handle_http_errors

logger = logging.getLogger(__name__)

# spaces.setup accepts a limited number of memberships besides the caller.
# Anyone beyond this many is added afterwards with members.create.
SETUP_MEMBERSHIP_LIMIT = 20

DISPLAY_NAME_MAX_LENGTH = 128
DESCRIPTION_MAX_LENGTH = 150
GUIDELINES_MAX_LENGTH = 5000

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SPACE_URL_RE = re.compile(
    r"(?:chat\.google\.com|mail\.google\.com/chat)/.*?(?:room|space)/([A-Za-z0-9_-]+)"
)


def _normalize_space_name(space: str) -> str:
    """Accept spaces/AAAA, a bare ID or a chat.google.com URL; return spaces/ID."""
    value = (space or "").strip()
    if not value:
        raise UserInputError("space is required (spaces/ID, an ID or a Chat URL).")
    match = _SPACE_URL_RE.search(value)
    if match:
        return f"spaces/{match.group(1)}"
    if value.startswith("spaces/"):
        return value
    if "/" in value:
        raise UserInputError(f"Unrecognised space reference: {value}")
    return f"spaces/{value}"


def _clean_emails(member_emails: Optional[List[str]], caller: str) -> List[str]:
    """Validate, de-duplicate and drop the caller (who is always a member)."""
    seen = set()
    result = []
    caller_lc = (caller or "").strip().lower()
    for raw in member_emails or []:
        email = (raw or "").strip().lower()
        if not email:
            continue
        if not _EMAIL_RE.match(email):
            raise UserInputError(f"Not a valid email address: {raw}")
        if email == caller_lc or email in seen:
            continue
        seen.add(email)
        result.append(email)
    return result


def _check_length(field: str, value: Optional[str], limit: int) -> None:
    if value is not None and len(value) > limit:
        raise UserInputError(
            f"{field} is {len(value)} characters; the limit is {limit}."
        )


def _membership_body(email: str) -> Dict[str, Any]:
    return {"member": {"name": f"users/{email}", "type": "HUMAN"}}


def _space_link(space: Dict[str, Any]) -> str:
    uri = space.get("spaceUri")
    if uri:
        return uri
    space_id = space.get("name", "").split("/")[-1]
    return f"https://mail.google.com/chat/u/0/#chat/space/{space_id}"


async def _add_members(
    service: Resource, space_name: str, emails: List[str]
) -> tuple[List[str], List[str]]:
    """Add each email to the space; return (added, failures)."""
    added: List[str] = []
    failures: List[str] = []
    for email in emails:
        try:
            await asyncio.to_thread(
                service.spaces()
                .members()
                .create(parent=space_name, body=_membership_body(email))
                .execute
            )
            added.append(email)
        except HttpError as e:
            status = getattr(e.resp, "status", "?")
            if status == 409:
                # Already a member (or already invited): not an error.
                added.append(f"{email} (already a member)")
            else:
                reason = e.reason if hasattr(e, "reason") else str(e)
                failures.append(f"{email}: HTTP {status} {reason}")
    return added, failures


@server.tool()  # type: ignore
@require_google_service("chat", "chat_spaces_create")  # type: ignore
@handle_http_errors("create_chat_space", service_type="chat")  # type: ignore
async def create_chat_space(
    service: Resource,
    user_google_email: str,
    display_name: str,
    member_emails: Optional[List[str]] = None,
    description: Optional[str] = None,
    external_user_allowed: bool = False,
) -> str:
    """
    Create a named Google Chat space and add people to it in one step. Not available in the official Google Chat connector.

    The signed-in user creates the space and becomes its manager. Ask the user
    to confirm the name and the member list before calling: every member gets
    a notification as soon as the space exists.

    Args:
        user_google_email (str): The user's Google email address. Required.
        display_name (str): Space name shown in Chat (max 128 characters). Must be unique in the organisation.
        member_emails (Optional[List[str]]): Email addresses of people to add. The caller is added automatically.
        description (Optional[str]): Short description of the space (max 150 characters).
        external_user_allowed (bool): Allow people from outside the organisation. Default False.

    Returns:
        str: The new space's resource name and link, plus who was added and any members that could not be added.
    """
    display_name = (display_name or "").strip()
    if not display_name:
        raise UserInputError("display_name is required.")
    _check_length("display_name", display_name, DISPLAY_NAME_MAX_LENGTH)
    _check_length("description", description, DESCRIPTION_MAX_LENGTH)
    emails = _clean_emails(member_emails, user_google_email)

    logger.info(
        "[create_chat_space] Email=%s name=%r members=%d",
        user_google_email,
        display_name,
        len(emails),
    )

    space_body: Dict[str, Any] = {
        "spaceType": "SPACE",
        "displayName": display_name,
        "externalUserAllowed": bool(external_user_allowed),
    }
    if description:
        space_body["spaceDetails"] = {"description": description}

    in_setup = emails[:SETUP_MEMBERSHIP_LIMIT]
    overflow = emails[SETUP_MEMBERSHIP_LIMIT:]

    try:
        space = await asyncio.to_thread(
            service.spaces()
            .setup(
                body={
                    "space": space_body,
                    "memberships": [_membership_body(e) for e in in_setup],
                }
            )
            .execute
        )
    except HttpError as e:
        if getattr(e.resp, "status", None) == 409:
            raise UserInputError(
                f"A space named '{display_name}' already exists. Pick a different display_name."
            ) from e
        raise

    space_name = space.get("name", "")
    added = list(in_setup)
    failures: List[str] = []
    if overflow:
        more, failures = await _add_members(service, space_name, overflow)
        added.extend(more)

    lines = [
        f"Created space '{space.get('displayName', display_name)}'.",
        f"Space: {space_name}",
        f"Link: {_space_link(space)}",
        f"Members added ({len(added)}): {', '.join(added) if added else 'none besides you'}",
    ]
    if failures:
        lines.append(f"Could not add ({len(failures)}):")
        lines.extend(f"- {f}" for f in failures)
    return "\n".join(lines)


@server.tool()  # type: ignore
@require_google_service("chat", "chat_memberships")  # type: ignore
@handle_http_errors("add_chat_space_members", service_type="chat")  # type: ignore
async def add_chat_space_members(
    service: Resource,
    user_google_email: str,
    space: str,
    member_emails: List[str],
) -> str:
    """
    Add people to an existing Google Chat space. Not available in the official Google Chat connector.

    The signed-in user must be allowed to add members to the space (usually a
    space manager). People already in the space are reported, not re-added.

    Args:
        user_google_email (str): The user's Google email address. Required.
        space (str): The space as spaces/ID, a bare ID or a chat.google.com / mail.google.com Chat link.
        member_emails (List[str]): Email addresses of people to add.

    Returns:
        str: Who was added and who could not be added, with the reason.
    """
    space_name = _normalize_space_name(space)
    emails = _clean_emails(member_emails, user_google_email)
    if not emails:
        raise UserInputError("member_emails has no addresses other than your own.")

    logger.info(
        "[add_chat_space_members] Email=%s space=%s members=%d",
        user_google_email,
        space_name,
        len(emails),
    )
    added, failures = await _add_members(service, space_name, emails)

    lines = [
        f"Space: {space_name}",
        f"Added ({len(added)}): {', '.join(added) or 'none'}",
    ]
    if failures:
        lines.append(f"Could not add ({len(failures)}):")
        lines.extend(f"- {f}" for f in failures)
    return "\n".join(lines)


@server.tool()  # type: ignore
@require_google_service("chat", "chat_spaces")  # type: ignore
@handle_http_errors("update_chat_space", service_type="chat")  # type: ignore
async def update_chat_space(
    service: Resource,
    user_google_email: str,
    space: str,
    display_name: Optional[str] = None,
    description: Optional[str] = None,
    guidelines: Optional[str] = None,
) -> str:
    """
    Rename a Google Chat space or change its description or guidelines. Not available in the official Google Chat connector.

    Only the fields you pass are changed; pass an empty string to clear the
    description or guidelines. The signed-in user must be a space manager.

    Args:
        user_google_email (str): The user's Google email address. Required.
        space (str): The space as spaces/ID, a bare ID or a Chat link.
        display_name (Optional[str]): New space name (max 128 characters).
        description (Optional[str]): New description (max 150 characters).
        guidelines (Optional[str]): New rules / guidelines text (max 5000 characters).

    Returns:
        str: The updated space's name, description and link.
    """
    space_name = _normalize_space_name(space)
    body: Dict[str, Any] = {}
    mask: List[str] = []

    if display_name is not None:
        display_name = display_name.strip()
        if not display_name:
            raise UserInputError("display_name cannot be empty.")
        _check_length("display_name", display_name, DISPLAY_NAME_MAX_LENGTH)
        body["displayName"] = display_name
        mask.append("displayName")
    if description is not None:
        _check_length("description", description, DESCRIPTION_MAX_LENGTH)
        body.setdefault("spaceDetails", {})["description"] = description
        mask.append("spaceDetails.description")
    if guidelines is not None:
        _check_length("guidelines", guidelines, GUIDELINES_MAX_LENGTH)
        body.setdefault("spaceDetails", {})["guidelines"] = guidelines
        mask.append("spaceDetails.guidelines")
    if not mask:
        raise UserInputError(
            "Pass at least one of display_name, description, guidelines."
        )

    logger.info(
        "[update_chat_space] Email=%s space=%s fields=%s",
        user_google_email,
        space_name,
        mask,
    )
    updated = await asyncio.to_thread(
        service.spaces()
        .patch(name=space_name, updateMask=",".join(mask), body=body)
        .execute
    )
    details = updated.get("spaceDetails", {})
    return "\n".join(
        [
            f"Updated space {space_name} ({', '.join(mask)}).",
            f"Name: {updated.get('displayName', '')}",
            f"Description: {details.get('description', '')}",
            f"Link: {_space_link(updated)}",
        ]
    )
