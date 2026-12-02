#!/usr/bin/env python3
"""Narrow AI-Ops repair; validate candidates without importing live modules."""
import ast
import copy
import os
import pathlib
import re
import shutil
import stat
import tempfile
from datetime import datetime
from types import SimpleNamespace
import sys

def replace(s, old, new):
    if s.count(old) != 1:
        raise RuntimeError("Unexpected source anchor: " + old[:85])
    return s.replace(old, new, 1)

def patch_ai(s):
    s = replace(s, '"lines": {"type": "integer", "minimum": 10, "maximum": 120}',
                '"lines": {"type": "integer", "description": "10–120 строк; по умолчанию 60. Сервер ограничивает диапазон."}')
    s = replace(s, 'n = max(10, min(int(args.get("lines", 60) or 60), 120))',
                'n = max(10, min(int(args.get("lines", 60) or 60), 120))' + '\n            # Keep the actual limit local; provider schema validation can mishandle numeric bounds.')
    return s

def patch_canary(s):
    s = replace(s, 'SOCKS = E("CANARY_SOCKS", "127.0.0.1:1081")  # Telegram из РФ — только через AdGuard',
                'SOCKS = E("CANARY_SOCKS", "127.0.0.1:1086")  # Active local Browsec SOCKS5')
    s = replace(s, 'cmd = ["curl", "-s", "-m", "20", "-K", "-"]',
                'cmd = ["curl", "-sS", "--noproxy", "", "-m", "20", "-K", "-"]')
    s = replace(s, '        return json.loads(r.stdout or "{}")',
                '        if r.returncode != 0:\n            return {"ok": False, "description": f"curl rc={r.returncode}"}\n        return json.loads(r.stdout or "{}")')
    s = replace(s, 'def main():', '''def delete_tg_message(chat_id, mid):
    """Retry bounded, idempotent Telegram cleanup; missing message is already gone."""
    result = {}
    for attempt in range(3):
        result = tg_call("deleteMessage", {"chat_id": chat_id, "message_id": mid})
        if result.get("ok") or "message to delete not found" in str(result.get("description", "")).lower():
            return True
        if attempt < 2:
            time.sleep(2)
    log("TG удалить не вышло:", str(result.get("description") or "empty API response")[:100])
    return False


def main():''')
    s = replace(s, '''    for chat_id, mid in all_tg:
        r = tg_call("deleteMessage", {"chat_id": chat_id, "message_id": mid})
        log("TG удалено" if r.get("ok") else f"TG удалить не вышло: {r.get('description', '')[:80]}")''',
                '''    tg_cleanup_failed = 0
    # Retain delivery observations even if deleting the reminder cascades its rows.
    for chat_id, mid in sorted(set(all_tg) | set(tg_rows)):
        if delete_tg_message(chat_id, mid):
            log("TG удалено")
        else:
            tg_cleanup_failed += 1''')
    s = replace(s, '    ok = not problems',
                '    if tg_cleanup_failed:\n        problems.append(f"TG: не удалено тестовых сообщений: {tg_cleanup_failed}")\n    ok = not problems')
    return s

def test_candidates(ai, canary):
    for source in (ai, canary):
        compile(source, "<candidate>", "exec")
    a = ast.parse(ai)
    tool = next(n for n in a.body if isinstance(n, ast.FunctionDef) and n.name == "run_tool")
    calls = []
    ns = dict(MAX_LLM_ACTIONS=3, LOG_SOURCES={"bot": "tail -n {n} synthetic"},
              mask=lambda s:s, sh=lambda cmd:(calls.append(cmd) or (0, "test")))
    exec(compile(ast.Module(body=[tool], type_ignores=[]), "<read_log>", "exec"), ns)
    for value, expected in [(200,120),(1,10),(60,60)]:
        assert ns["run_tool"]("read_log", {"source":"bot","lines":value}, {}, [], [0]) == "test"
        assert calls[-1] == f"tail -n {expected} synthetic"
    assert ns["run_tool"]("read_log", {"source":"invalid","lines":100}, {}, [], [0]) == "неизвестный источник"
    assert len(calls) == 3
    assert '"minimum": 10, "maximum": 120' not in ai
    b = ast.parse(canary)
    nodes = [n for n in b.body if isinstance(n, ast.FunctionDef) and n.name == "delete_tg_message"]
    assert len(nodes) == 1
    for responses, expected, count in [
        ([{"ok": True}], True, 1),
        ([{"ok":False},{"ok":True}], True, 2),
        ([{"ok":False,"description":"Bad Request: message to delete not found"}], True, 1),
        ([{"ok":False}]*3, False, 3),
    ]:
        attempts = []
        sequence = iter(responses)
        def fake(method, params):
            assert method == "deleteMessage" and params == {"chat_id":1,"message_id":2}
            attempts.append(1)
            return next(sequence)
        env = dict(tg_call=fake, time=SimpleNamespace(sleep=lambda _:None), log=lambda *args:None)
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "<cleanup>", "exec"), env)
        assert env["delete_tg_message"](1,2) is expected
        assert len(attempts) == count
    print("ISOLATED_TESTS=PASS", flush=True)

def main():
    root = pathlib.Path(sys.argv[1] if len(sys.argv)>1 else "/root/ai_ops")
    paths = [root/"ai_ops.py", root/"rem_canary.py"]
    if any(p.is_symlink() or not p.is_file() for p in paths):
        raise RuntimeError("Expected regular files")
    originals = [p.read_text(encoding="utf-8") for p in paths]
    candidates = [patch_ai(originals[0]), patch_canary(originals[1])]
    test_candidates(*candidates)
    if "--apply" not in sys.argv:
        return
    backup = pathlib.Path(tempfile.mkdtemp(prefix="npcore-aiops-20261202-", dir="/var/backups"))
    for p in paths:
        shutil.copy2(p, backup/p.name)
    staged = []
    installed = []
    try:
        for p, s in zip(paths,candidates):
            fd, name = tempfile.mkstemp(prefix=".repair-", dir=root)
            tmp = pathlib.Path(name)
            staged.append(tmp)
            with os.fdopen(fd,"w",encoding="utf-8") as f:
                f.write(s)
                f.flush()
                os.fsync(f.fileno())
            st=p.stat()
            os.chmod(tmp,stat.S_IMODE(st.st_mode))
            os.chown(tmp,st.st_uid,st.st_gid)
        assert [p.read_text(encoding="utf-8") for p in paths] == originals
        for p,tmp in zip(paths,staged):
            os.replace(tmp,p)
            installed.append(p)
        print("BACKUP="+str(backup))
        print("PATCH_APPLIED=YES")
    except BaseException:
        for p in installed:
            shutil.copy2(backup/p.name,p)
        raise
    finally:
        for tmp in staged:
            tmp.unlink(missing_ok=True)

if __name__ == "__main__":
    main()
