"""Tests for the Google Chat space management tools."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

from auth.scopes import (  # noqa: E402
    CHAT_MEMBERSHIPS_SCOPE,
    CHAT_SPACES_CREATE_SCOPE,
    CHAT_SPACES_SCOPE,
    get_scopes_for_tools,
    has_required_scopes,
)
from core.utils import UserInputError  # noqa: E402
from gchat import chat_tools  # noqa: E402
from gchat.chat_tools import (  # noqa: E402
    _clean_emails,
    _normalize_space_name,
)


def _unwrap(tool):
    """Get the undecorated coroutine behind @server.tool and the auth decorators."""
    fn = getattr(tool, "fn", tool)
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    return fn


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("spaces/AAQA1234", "spaces/AAQA1234"),
        ("AAQA1234", "spaces/AAQA1234"),
        (" AAQA1234 ", "spaces/AAQA1234"),
        ("https://chat.google.com/room/AAQA1234?cls=7", "spaces/AAQA1234"),
        ("https://mail.google.com/chat/u/0/#chat/space/AAQA1234", "spaces/AAQA1234"),
    ],
)
def test_normalize_space_name(raw, expected):
    assert _normalize_space_name(raw) == expected


@pytest.mark.parametrize("raw", ["", "  ", "users/abc"])
def test_normalize_space_name_rejects_garbage(raw):
    with pytest.raises(UserInputError):
        _normalize_space_name(raw)


def test_clean_emails_dedupes_lowercases_and_drops_caller():
    result = _clean_emails(
        ["A@k2.pl", "a@k2.pl", " b@k2.pl ", "", "me@k2.pl"], "Me@k2.pl"
    )
    assert result == ["a@k2.pl", "b@k2.pl"]


def test_clean_emails_rejects_invalid():
    with pytest.raises(UserInputError):
        _clean_emails(["not-an-email"], "me@k2.pl")


def test_chat_scopes_requested_and_hierarchy():
    scopes = set(get_scopes_for_tools(["chat"]))
    assert {CHAT_SPACES_SCOPE, CHAT_MEMBERSHIPS_SCOPE} <= scopes
    assert CHAT_SPACES_CREATE_SCOPE not in scopes
    assert has_required_scopes([CHAT_SPACES_SCOPE], [CHAT_SPACES_CREATE_SCOPE])
    assert not has_required_scopes([CHAT_SPACES_CREATE_SCOPE], [CHAT_SPACES_SCOPE])


def _service_with_setup_result(result):
    service = MagicMock()
    service.spaces.return_value.setup.return_value.execute.return_value = result
    service.spaces.return_value.members.return_value.create.return_value.execute.return_value = {}
    return service


@pytest.mark.asyncio
async def test_create_chat_space_sends_setup_and_overflow_members():
    service = _service_with_setup_result(
        {
            "name": "spaces/NEW1",
            "displayName": "Projekt X",
            "spaceUri": "https://chat.google.com/room/NEW1",
        }
    )
    emails = [f"user{i}@k2.pl" for i in range(52)]
    create = _unwrap(chat_tools.create_chat_space)
    out = await create(
        service=service,
        user_google_email="me@k2.pl",
        display_name="Projekt X",
        member_emails=emails + ["me@k2.pl"],
        description="Opis",
    )

    body = service.spaces.return_value.setup.call_args.kwargs["body"]
    assert body["space"] == {
        "spaceType": "SPACE",
        "displayName": "Projekt X",
        "externalUserAllowed": False,
        "spaceDetails": {"description": "Opis"},
    }
    assert len(body["memberships"]) == chat_tools.SETUP_MEMBERSHIP_LIMIT
    assert body["memberships"][0] == {
        "member": {"name": "users/user0@k2.pl", "type": "HUMAN"}
    }

    create_calls = (
        service.spaces.return_value.members.return_value.create.call_args_list
    )
    assert [c.kwargs["parent"] for c in create_calls] == ["spaces/NEW1"] * 3
    assert "spaces/NEW1" in out
    assert "https://chat.google.com/room/NEW1" in out
    assert "Members added (52)" in out


@pytest.mark.asyncio
async def test_create_chat_space_validates_lengths():
    create = _unwrap(chat_tools.create_chat_space)
    with pytest.raises(UserInputError):
        await create(
            service=MagicMock(), user_google_email="me@k2.pl", display_name="x" * 129
        )
    with pytest.raises(UserInputError):
        await create(
            service=MagicMock(),
            user_google_email="me@k2.pl",
            display_name="ok",
            description="d" * 151,
        )


@pytest.mark.asyncio
async def test_update_chat_space_builds_update_mask():
    service = MagicMock()
    service.spaces.return_value.patch.return_value.execute.return_value = {
        "name": "spaces/S1",
        "displayName": "Nowa",
        "spaceDetails": {"description": ""},
    }
    update = _unwrap(chat_tools.update_chat_space)
    await update(
        service=service,
        user_google_email="me@k2.pl",
        space="S1",
        display_name="Nowa",
        description="",
    )
    kwargs = service.spaces.return_value.patch.call_args.kwargs
    assert kwargs["name"] == "spaces/S1"
    assert kwargs["updateMask"] == "displayName,spaceDetails.description"
    assert kwargs["body"] == {
        "displayName": "Nowa",
        "spaceDetails": {"description": ""},
    }


@pytest.mark.asyncio
async def test_update_chat_space_requires_a_field():
    update = _unwrap(chat_tools.update_chat_space)
    with pytest.raises(UserInputError):
        await update(service=MagicMock(), user_google_email="me@k2.pl", space="S1")
