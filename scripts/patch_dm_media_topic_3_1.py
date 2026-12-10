"""Source-pinned NPCore DM Monitor 3.0 -> 3.1 topic routing patch."""
import hashlib

OLD_SHA = 'cb3837b84e936ff2a9c83be7e49203fac9ef7c0e6cce9a20ed183b76b5d1eec0'
NEW_SHA = '0698903a5427d751f9bf7bae335ba6a7deb692adc9f5f7146277a5b887668812'

ROUTE = '''async def destination(bot, chat_id, topic_id, owner_id):
    if type(owner_id) is not int or owner_id <= 0:
        raise ValueError('invalid owner')
    private = {'chat_id': owner_id}
    if type(chat_id) is not int or chat_id >= 0 or type(topic_id) is not int or topic_id <= 0:
        return private

    async def verify():
        chat = await bot.get_chat(chat_id)
        if (getattr(chat, 'type', None) != 'supergroup' or not getattr(chat, 'is_forum', False)
                or getattr(chat, 'username', None) or getattr(chat, 'active_usernames', None)
                or getattr(chat, 'has_visible_history', False)):
            return False
        me = await bot.get_me()
        if type(me.id) is not int or me.id == owner_id:
            return False
        if await bot.get_chat_member_count(chat_id) != 2:
            return False
        owner = await bot.get_chat_member(chat_id, owner_id)
        member = await bot.get_chat_member(chat_id, me.id)
        return (getattr(owner, 'status', None) == 'creator'
                and getattr(member, 'status', None) in ('administrator', 'member'))
    try:
        if await asyncio.wait_for(verify(), timeout=12):
            return {'chat_id': chat_id, 'message_thread_id': topic_id}
    except Exception:
        pass
    return private
'''


def patch(source):
    digest = hashlib.sha256(source).hexdigest()
    if digest == NEW_SHA:
        return source
    if digest != OLD_SHA:
        raise ValueError('DM_RECEIVER_SOURCE_CHANGED')
    text = source.decode('utf-8')
    a = text.index('async def destination(')
    b = text.index('\n\nasync def send(', a)
    text = text[:a] + ROUTE.rstrip() + text[b:]
    anchor = "            return web.json_response({'ok':True,'attachment_delivered':delivered})\n    return handler"
    if text.count(anchor) != 1:
        raise ValueError('DM_RECEIVER_ANCHOR_CHANGED')
    text = text.replace(anchor, "            return web.json_response({'ok':True,'attachment_delivered':delivered,\n                                      'delivery_route':'topic' if 'message_thread_id' in route else 'private'})\n    return handler")
    compile(text, 'npcore_dm_media_receiver.py', 'exec')
    out = text.encode('utf-8')
    if hashlib.sha256(out).hexdigest() != NEW_SHA:
        raise ValueError('DM_RECEIVER_PATCH_HASH_MISMATCH')
    return out
