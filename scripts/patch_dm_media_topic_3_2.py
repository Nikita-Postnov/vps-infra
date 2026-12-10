"""Allow verified two-member private forums with visible history.

Telegram forum mode can require visible history. This does not isolate old
messages from future members: keep the group owner-only and do not invite
others. The existing per-send membership checks and protected content remain.
"""
import hashlib

OLD_SHA = "0698903a5427d751f9bf7bae335ba6a7deb692adc9f5f7146277a5b887668812"
NEW_SHA = "cb8b51af19ba18eba8ec178b4e6fb3008fa57d2c27070edb7179b9de68e6abe2"
OLD = b" or getattr(chat, 'active_usernames', None)\n                or getattr(chat, 'has_visible_history', False)):"
NEW = b" or getattr(chat, 'active_usernames', None)):"


def patch(source):
    digest = hashlib.sha256(source).hexdigest()
    if digest == NEW_SHA:
        return source
    if digest != OLD_SHA or source.count(OLD) != 1:
        raise ValueError("DM_RECEIVER_SOURCE_CHANGED")
    result = source.replace(OLD, NEW, 1)
    if hashlib.sha256(result).hexdigest() != NEW_SHA:
        raise ValueError("DM_RECEIVER_PATCH_HASH_MISMATCH")
    compile(result, "npcore_dm_media_receiver.py", "exec")
    return result
