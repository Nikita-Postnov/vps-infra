"""
E2E-проверка переноса записей Mini App (POST /api/convert).

Бьёт по РЕАЛЬНОЙ логике dashboard.py (_extract_text/_create_target/_delete_source
и хендлер api_convert), но все данные изолированы:
  - notes.json / todos.json → временные файлы во временной папке
  - reminders → временная sqlite-БД; схема таблицы зеркалится с боевой БД,
    если она доступна по DB_PATH (на VPS), иначе берётся встроенная.

Запуск на VPS:
    cd /root/dashboard
    venv/bin/python -m pytest test_convert.py -v
(или просто venv/bin/python test_convert.py — внизу есть self-run)
"""
import asyncio
import json
import os
import sqlite3
import sys
import time
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dashboard as D

OWNER = D.ADMIN_USER_ID_FOR_REMINDERS  # 507121583

# Встроенная схема — fallback, когда боевой БД рядом нет (напр., в песочнице).
_FALLBACK_SCHEMA = """
CREATE TABLE reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER,
    user_id INTEGER,
    thread_id INTEGER,
    text TEXT,
    kind TEXT,
    interval_seconds INTEGER,
    weekday_time_hhmm TEXT,
    next_run_utc_ts INTEGER,
    enabled INTEGER,
    created_at_utc_ts INTEGER,
    source TEXT,
    geo_lat REAL, geo_lon REAL, geo_radius_m INTEGER, geo_place_name TEXT
)
"""


def _reminders_schema_sql(real_db_path):
    """Берём CREATE TABLE боевой таблицы (если БД есть), иначе fallback."""
    if os.path.exists(real_db_path):
        try:
            c = sqlite3.connect(real_db_path)
            try:
                row = c.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='reminders'"
                ).fetchone()
            finally:
                c.close()
            if row and row[0]:
                return row[0]  # точная боевая схема
        except Exception:
            pass
    return _FALLBACK_SCHEMA


class Env:
    """Изолированное окружение: подменяет пути модуля на временные."""
    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="convtest_")
        self.notes = os.path.join(self.dir, "notes.json")
        self.todos = os.path.join(self.dir, "todos.json")
        self.db = os.path.join(self.dir, "reminders.db")
        self._saved = {}

    def setup(self, notes=None, todos=None):
        # mirror боевой схемы reminders (до подмены DB_PATH)
        schema = _reminders_schema_sql(D.DB_PATH)
        conn = sqlite3.connect(self.db)
        try:
            conn.executescript(schema)
            conn.commit()
        finally:
            conn.close()
        # сидируем JSON
        with open(self.notes, "w", encoding="utf-8") as f:
            json.dump(notes if notes is not None else [], f, ensure_ascii=False)
        with open(self.todos, "w", encoding="utf-8") as f:
            json.dump(todos if todos is not None else {}, f, ensure_ascii=False)
        # подменяем глобальные пути модуля
        for attr, val in (("_NOTES_PATH", self.notes),
                          ("_TODOS_PATH", self.todos),
                          ("DB_PATH", self.db)):
            self._saved[attr] = getattr(D, attr)
            setattr(D, attr, val)
        return self

    def teardown(self):
        for attr, val in self._saved.items():
            setattr(D, attr, val)

    # ── helpers чтения состояния ──
    def read_notes(self):
        with open(self.notes, encoding="utf-8") as f:
            return json.load(f)

    def read_todos(self):
        with open(self.todos, encoding="utf-8") as f:
            return json.load(f)

    def visible_todos(self):
        """Зеркало логики GET /api/todos: что реально увидит MiniApp."""
        data = self.read_todos()
        if not isinstance(data, dict):
            return data if isinstance(data, list) else []
        owner = str(D._ADMIN_USER_ID)
        user_data = data.get(owner)
        if not isinstance(user_data, dict):
            user_data = data
        out = []
        for lst, items in user_data.items():
            if isinstance(items, list):
                for it in items:
                    if isinstance(it, dict):
                        it = dict(it); it["list"] = lst
                        out.append(it)
        return out

    def seed_reminder(self, text, ts):
        conn = sqlite3.connect(self.db)
        try:
            cur = conn.execute(
                "INSERT INTO reminders (chat_id, user_id, thread_id, text, kind, "
                "interval_seconds, weekday_time_hhmm, next_run_utc_ts, enabled, "
                "created_at_utc_ts, source) "
                "VALUES (?,?,NULL,?,'once',NULL,NULL,?,?,?, 'tg')",
                (OWNER, OWNER, text, ts, D.ENABLED_ACTIVE, int(time.time())),
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    def reminders(self):
        conn = sqlite3.connect(self.db)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM reminders ORDER BY id").fetchall()]
        finally:
            conn.close()


def convert(**kw):
    body = D._ConvertBody(**kw)
    return asyncio.run(D.api_convert(body))


def _future(seconds=3600):
    """Локальная строка времени (МСК) на seconds вперёд + ожидаемый utc ts."""
    msk_now = D._rem_dt.now(D.MSK)
    target = msk_now + D.timedelta(seconds=seconds)
    s = target.strftime("%Y-%m-%dT%H:%M")
    expected_ts = D._rem_local_to_utc_ts(s)
    return s, expected_ts


# ─────────────────────────── ТЕСТЫ ───────────────────────────

def test_note_to_todo():
    e = Env().setup(notes=[{"id": 5, "text": "купить хлеб"}])
    try:
        r = convert(from_type="note", id=5, to_type="todo")
        assert r["ok"] is True, r
        assert e.read_notes() == [], "источник-заметка должен исчезнуть"
        flat = e.visible_todos()
        assert any(t["text"] == "купить хлеб" for t in flat), flat
    finally:
        e.teardown()


def test_note_to_reminder_future():
    e = Env().setup(notes=[{"id": 9, "text": "позвонить врачу"}])
    try:
        when, exp_ts = _future(3600)
        r = convert(from_type="note", id=9, to_type="reminder", datetime=when)
        assert r["ok"] is True, r
        assert e.read_notes() == [], "источник цел при успешном переносе — должен исчезнуть"
        rems = e.reminders()
        assert len(rems) == 1, rems
        assert rems[0]["text"] == "позвонить врачу"
        assert rems[0]["next_run_utc_ts"] == exp_ts, (rems[0]["next_run_utc_ts"], exp_ts)
        assert rems[0]["kind"] == "once"
        assert rems[0]["enabled"] == D.ENABLED_ACTIVE
    finally:
        e.teardown()


def test_note_to_reminder_past_is_atomic():
    """Время в прошлом → reminder НЕ создаётся, источник ЦЕЛ."""
    e = Env().setup(notes=[{"id": 1, "text": "важная заметка"}])
    try:
        past = (D._rem_dt.now(D.MSK) - D.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        r = convert(from_type="note", id=1, to_type="reminder", datetime=past)
        assert r["ok"] is False, r
        assert "past" in r["error"], r
        assert e.read_notes() == [{"id": 1, "text": "важная заметка"}], "источник ДОЛЖЕН остаться"
        assert e.reminders() == [], "напоминание создаваться НЕ должно"
    finally:
        e.teardown()


def test_note_to_reminder_no_datetime_is_atomic():
    """Без datetime → ошибка, источник цел."""
    e = Env().setup(notes=[{"id": 2, "text": "x"}])
    try:
        r = convert(from_type="note", id=2, to_type="reminder")  # datetime=None
        assert r["ok"] is False and "datetime" in r["error"], r
        assert e.read_notes() == [{"id": 2, "text": "x"}]
        assert e.reminders() == []
    finally:
        e.teardown()


def test_todo_to_note():
    e = Env().setup(todos={str(OWNER): {"default": [{"id": 7, "text": "помыть машину", "done": False}]}})
    try:
        r = convert(from_type="todo", id=7, to_type="note")
        assert r["ok"] is True, r
        notes = e.read_notes()
        assert any(n["text"] == "помыть машину" for n in notes), notes
        flat = e.visible_todos()
        assert all(t["id"] != 7 for t in flat), "задача должна исчезнуть"
    finally:
        e.teardown()


def test_todo_to_reminder_future():
    e = Env().setup(todos={str(OWNER): {"work": [{"id": 11, "text": "сдать отчёт", "done": False}]}})
    try:
        when, exp_ts = _future(7200)
        r = convert(from_type="todo", id=11, to_type="reminder", datetime=when)
        assert r["ok"] is True, r
        rems = e.reminders()
        assert len(rems) == 1 and rems[0]["text"] == "сдать отчёт", rems
        assert rems[0]["next_run_utc_ts"] == exp_ts
        flat = e.visible_todos()
        assert all(t["id"] != 11 for t in flat), "задача должна исчезнуть"
    finally:
        e.teardown()


def test_reminder_to_note():
    e = Env().setup()
    try:
        _, ts = _future(3600)
        rid = e.seed_reminder("выпить таблетку", ts)
        r = convert(from_type="reminder", id=rid, to_type="note")
        assert r["ok"] is True, r
        assert any(n["text"] == "выпить таблетку" for n in e.read_notes()), e.read_notes()
        assert e.reminders() == [], "напоминание-источник должно исчезнуть"
    finally:
        e.teardown()


def test_reminder_to_todo():
    e = Env().setup()
    try:
        _, ts = _future(3600)
        rid = e.seed_reminder("забрать посылку", ts)
        r = convert(from_type="reminder", id=rid, to_type="todo", list="errands")
        assert r["ok"] is True, r
        flat = e.visible_todos()
        errands = [t for t in flat if t.get("list") == "errands"]
        assert any(t["text"] == "забрать посылку" for t in errands), flat
        assert e.reminders() == [], "напоминание-источник должно исчезнуть"
    finally:
        e.teardown()


def test_empty_source_not_consumed():
    """Пустой текст источника → 'source not found or empty', ничего не трогаем."""
    e = Env().setup(notes=[{"id": 3, "text": "   "}])
    try:
        r = convert(from_type="note", id=3, to_type="todo")
        assert r["ok"] is False and "source" in r["error"], r
        assert e.read_notes() == [{"id": 3, "text": "   "}], "пустой источник не должен удаляться"
        assert e.read_todos() in ({}, []), "цель создаваться не должна"
    finally:
        e.teardown()


def test_same_type_rejected():
    e = Env().setup(notes=[{"id": 4, "text": "abc"}])
    try:
        r = convert(from_type="note", id=4, to_type="note")
        assert r["ok"] is False and "same type" in r["error"], r
        assert e.read_notes() == [{"id": 4, "text": "abc"}]
    finally:
        e.teardown()


def test_missing_source():
    e = Env().setup(notes=[])
    try:
        r = convert(from_type="note", id=999, to_type="todo")
        assert r["ok"] is False and "source" in r["error"], r
    finally:
        e.teardown()


def test_delete_failure_returns_warning():
    """Цель создана, но удаление источника упало → ok=True + warning (без молчаливого дубля)."""
    e = Env().setup(notes=[{"id": 8, "text": "дубль-кейс"}])
    saved = D._delete_source
    try:
        D._delete_source = lambda ft, rid: False  # имитируем сбой удаления
        r = convert(from_type="note", id=8, to_type="todo")
        assert r["ok"] is True and "warning" in r, r
        # цель создана
        flat = e.visible_todos()
        assert any(t["text"] == "дубль-кейс" for t in flat), "цель должна быть создана"
    finally:
        D._delete_source = saved
        e.teardown()


def test_id_uniqueness_after_chain():
    """note→todo, затем ещё одна note→todo: id задач не должны коллизировать."""
    e = Env().setup(
        notes=[{"id": 1, "text": "первая"}, {"id": 2, "text": "вторая"}],
        todos={str(OWNER): {"default": [{"id": 50, "text": "уже была", "done": False}]}},
    )
    try:
        assert convert(from_type="note", id=1, to_type="todo")["ok"]
        assert convert(from_type="note", id=2, to_type="todo")["ok"]
        flat = e.visible_todos()
        ids = [t["id"] for t in flat]
        assert len(ids) == len(set(ids)), ("коллизия id задач", ids)
        assert len(flat) == 3, flat  # 1 была + 2 перенесены
    finally:
        e.teardown()



def test_empty_todos_writes_owner_keyed():
    """Регресс: при пустом todos.json ({}) конверсия пишет под ключ владельца,
    а не в плоскую структуру — иначе дозапись бота осиротит перенесённую задачу."""
    e = Env().setup(notes=[{"id": 1, "text": "перенос в пустой файл"}])
    try:
        assert convert(from_type="note", id=1, to_type="todo")["ok"]
        raw = e.read_todos()
        assert str(OWNER) in raw, ("ожидалась owner-keyed структура, получено:", raw)
        # имитируем дозапись бота в owner-секцию и проверяем, что обе видны
        raw[str(OWNER)].setdefault("default", []).append({"id": 99, "text": "из бота", "done": False})
        import json as _j
        _j.dump(raw, open(e.todos, "w", encoding="utf-8"), ensure_ascii=False)
        seen = [t["text"] for t in e.visible_todos()]
        assert "перенос в пустой файл" in seen and "из бота" in seen, seen
    finally:
        e.teardown()

TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]

if __name__ == "__main__":
    print(f"DB schema source: {'боевая БД' if os.path.exists(D.DB_PATH) else 'fallback (встроенная)'}")
    print(f"Прогон {len(TESTS)} тестов...\n")
    passed, failed = 0, 0
    for fn in TESTS:
        try:
            fn()
            print(f"  PASS  {fn.__name__}")
            passed += 1
        except AssertionError as ex:
            print(f"  FAIL  {fn.__name__}: {ex}")
            failed += 1
        except Exception as ex:
            print(f"  ERROR {fn.__name__}: {type(ex).__name__}: {ex}")
            failed += 1
    print(f"\nИтог: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
