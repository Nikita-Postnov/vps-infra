"""Тест birthday CRUD в dashboard.py. Изолированные данные, проверка shared-safety (VK не трогаем)."""
import json, os, tempfile, sys, asyncio
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dashboard as D

VK_OWNER = 508804553

class Env:
    def __init__(self, entries):
        fd, self.path = tempfile.mkstemp(suffix=".json"); os.close(fd)
        json.dump(entries, open(self.path, "w", encoding="utf-8"), ensure_ascii=False)
        self._saved = D._BDAY_PATH; D._BDAY_PATH = self.path
    def read(self): return json.load(open(self.path, encoding="utf-8"))
    def teardown(self): D._BDAY_PATH = self._saved; os.unlink(self.path)

def _own(name, day, month, by=None, chat=-1003710661511, thread=4238):
    return {"name": name, "day": day, "month": month, "birth_year": by,
            "reminder_text": f"x {name}", "chat_id": chat, "thread_id": thread,
            "user_id": D._ADMIN_USER_ID}
def _vk(name, day, month):
    return {"name": name, "day": day, "month": month, "birth_year": None,
            "reminder_text": f"x {name}", "chat_id": 999, "thread_id": None, "user_id": VK_OWNER}

def L():  return asyncio.run(D.api_birthdays_list())
def C(b): return asyncio.run(D.api_birthday_create(b))
def U(i,p): return asyncio.run(D.api_birthday_update(i,p))
def X(i): return asyncio.run(D.api_birthday_delete(i))

def test_list_only_owner():
    e = Env([_own("Аня",5,6), _vk("ЧужойVK",1,1), _own("Боря",10,3)])
    try:
        r = L(); names=[x["name"] for x in r]
        assert "ЧужойVK" not in names, "чужая просочилась"
        assert set(names)=={"Аня","Боря"}, names
        bn={x["name"]:x["idx"] for x in r}
        assert bn["Аня"]==0 and bn["Боря"]==1, bn
    finally: e.teardown()

def test_create_inherits_context():
    e = Env([_own("Аня",5,6,chat=-100777,thread=42)])
    try:
        assert C({"name":"Папа","day":1,"month":1,"birth_year":1960})["ok"]
        n=[b for b in e.read() if b["name"]=="Папа"][0]
        assert n["chat_id"]==-100777 and n["thread_id"]==42, "не унаследовал"
        assert n["user_id"]==D._ADMIN_USER_ID and n["birth_year"]==1960
        assert "1 января" in n["reminder_text"], n["reminder_text"]
    finally: e.teardown()

def test_validation():
    e = Env([])
    try:
        assert C({"name":"","day":5,"month":6})["ok"] is False
        assert C({"name":"X","day":99,"month":6})["ok"] is False
        assert C({"name":"X","day":5,"month":13})["ok"] is False
        assert C({"name":"X","day":31,"month":2})["ok"] is False
        assert C({"name":"X","day":29,"month":2})["ok"] is True
    finally: e.teardown()

def test_update_with_foreign_interleaved():
    e = Env([_own("Аня",5,6), _vk("ЧужойVK",1,1), _own("Боря",10,3)])
    try:
        assert U(0, {"name":"Аня Новая"})["ok"]
        d=e.read()
        vk=[b for b in d if b["user_id"]==VK_OWNER]
        assert len(vk)==1 and vk[0]["name"]=="ЧужойVK", "задели чужую"
        assert d[0]["name"]=="Аня Новая" and d[2]["name"]=="Боря"
    finally: e.teardown()

def test_delete_with_foreign():
    e = Env([_own("Аня",5,6), _vk("ЧужойVK",1,1), _own("Боря",10,3)])
    try:
        assert X(1)["ok"]
        names=[b["name"] for b in e.read()]
        assert "Боря" not in names and "Аня" in names and "ЧужойVK" in names
    finally: e.teardown()

def test_delete_out_of_range():
    e = Env([_own("Аня",5,6)])
    try:
        assert X(5)["ok"] is False and X(-1)["ok"] is False
        assert len(e.read())==1
    finally: e.teardown()

def test_foreign_untouched_on_create():
    e = Env([_vk("ЧужойVK",1,1)])
    try:
        C({"name":"Мой","day":2,"month":2})
        vk=[b for b in e.read() if b["user_id"]==VK_OWNER]
        assert len(vk)==1, "чужая изменилась"
    finally: e.teardown()

def test_empty_file():
    e = Env([])
    try:
        assert L()==[]
        assert C({"name":"Первый","day":1,"month":1})["ok"]
        assert len(L())==1
    finally: e.teardown()

if __name__=="__main__":
    ts=[v for k,v in sorted(globals().items()) if k.startswith("test_")]
    p=f=0
    for fn in ts:
        try: fn(); print(f"  PASS  {fn.__name__}"); p+=1
        except AssertionError as ex: print(f"  FAIL  {fn.__name__}: {ex}"); f+=1
        except Exception as ex: print(f"  ERROR {fn.__name__}: {type(ex).__name__}: {ex}"); f+=1
    print(f"\nИтог: {p} passed, {f} failed"); sys.exit(1 if f else 0)
