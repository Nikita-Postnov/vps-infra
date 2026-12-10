import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

root = Path(__file__).resolve().parents[1]
def load(name):
    spec = importlib.util.spec_from_file_location(name, root / "scripts" / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

old = load("patch_dm_media_topic_3_1")
new = load("patch_dm_media_topic_3_2")
source = old.ROUTE.encode()
assert source.count(new.OLD) == 1
scope = {"asyncio": asyncio}
exec(source.replace(new.OLD, new.NEW), scope)
destination = scope["destination"]

def fixture():
    bot = AsyncMock()
    bot.get_chat.return_value = SimpleNamespace(type="supergroup", is_forum=True,
        username=None, active_usernames=[], has_visible_history=True)
    bot.get_me.return_value = SimpleNamespace(id=12)
    bot.get_chat_member_count.return_value = 2
    async def member(cid, uid):
        return SimpleNamespace(status="creator" if uid == 42 else "administrator")
    bot.get_chat_member.side_effect = member
    return bot

def route(bot, topic=99):
    return asyncio.run(destination(bot, -1001, topic, 42))

@pytest.mark.parametrize("history", [True, False])
def test_owner_only_forum(history):
    bot = fixture()
    bot.get_chat.return_value.has_visible_history = history
    assert route(bot) == {"chat_id": -1001, "message_thread_id": 99}

@pytest.mark.parametrize("field,value", [
    ("username", "public"), ("active_usernames", ["public"]),
    ("is_forum", False), ("type", "channel")])
def test_untrusted_chat_falls_back(field, value):
    bot = fixture()
    setattr(bot.get_chat.return_value, field, value)
    assert route(bot) == {"chat_id": 42}

def test_extra_member_falls_back():
    bot = fixture()
    bot.get_chat_member_count.return_value = 3
    assert route(bot) == {"chat_id": 42}

def test_api_failure_falls_back():
    bot = fixture()
    bot.get_chat.side_effect = OSError()
    assert route(bot) == {"chat_id": 42}

def test_non_creator_falls_back():
    bot = fixture()
    bot.get_chat_member.side_effect = None
    bot.get_chat_member.return_value = SimpleNamespace(status="member")
    assert route(bot) == {"chat_id": 42}

def test_invalid_topic():
    assert route(fixture(), 0) == {"chat_id": 42}

def test_unrecognized_source_never_changes():
    with pytest.raises(ValueError, match="DM_RECEIVER_SOURCE_CHANGED"):
        new.patch(b"unknown version")
