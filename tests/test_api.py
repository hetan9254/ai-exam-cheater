import base64
import os
import pytest
import ai
from app import create_app, load_env

JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xd9").decode()
AUTH = {"Authorization": "Basic " + base64.b64encode(b"admin:pw").decode()}
EVENT = {"student": 1, "kind": "leaning", "at_seconds": 3, "duration": 2, "snapshot": JPEG}


@pytest.fixture
def client(tmp_path):
    return create_app(str(tmp_path / "t.db"), "pw").test_client()


def test_login_required(client):
    assert client.get("/").status_code == 401
    assert client.get("/", headers=AUTH).status_code == 200


def test_full_review_flow(client):
    sid = client.post("/api/sessions", json={"name": "Maths"}, headers=AUTH).json["id"]
    eid = client.post(f"/api/sessions/{sid}/events", json=EVENT, headers=AUTH).json["id"]
    assert client.get(f"/api/events/{eid}/snapshot", headers=AUTH).data.startswith(b"\xff\xd8")
    r = client.patch(f"/api/events/{eid}", json={"status": "dismissed", "note": "=1+1"}, headers=AUTH)
    assert r.status_code == 204
    assert "'=1+1" in client.get(f"/api/sessions/{sid}/export.csv", headers=AUTH).text
    assert client.delete(f"/api/sessions/{sid}", headers=AUTH).status_code == 204
    assert client.get(f"/api/events/{eid}/snapshot", headers=AUTH).status_code == 404


@pytest.mark.parametrize("bad", [
    {"kind": "nope"}, {"student": 0}, {"snapshot": "data:text/html;base64,AAAA"},
    {"snapshot": 5}, {"at_seconds": "nan"}, {"student": None},
])
def test_rejects_bad_events(client, bad):
    sid = client.post("/api/sessions", json={"name": "x"}, headers=AUTH).json["id"]
    r = client.post(f"/api/sessions/{sid}/events", json={**EVENT, **bad}, headers=AUTH)
    assert r.status_code == 400


def test_form_posts_blocked(client):
    assert client.post("/api/sessions", data={"name": "x"}, headers=AUTH).status_code == 415


def test_similarity(client):
    text = "the mitochondria is the powerhouse of the cell and makes energy"
    answers = [{"student": "1", "text": text}, {"student": "2", "text": text},
               {"student": "3", "text": "plants use sunlight to build sugar from water"}]
    pairs = client.post("/api/similarity", json={"answers": answers}, headers=AUTH).json["pairs"]
    assert [(p["a"], p["b"]) for p in pairs] == [("1", "2")]


def test_llm_needs_key(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert client.post("/api/query", json={"text": "hi"}, headers=AUTH).status_code == 503


def test_llm_filter_is_validated(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(ai, "ask", lambda *a: 'ok {"student": 2, "kind": "drop table", "after": 5}')
    r = client.post("/api/query", json={"text": "student 2"}, headers=AUTH)
    assert r.json["filter"] == {"student": 2, "after": 5}


def test_pager(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVICE_TOKEN", "tok")
    c = create_app(str(tmp_path / "d.db"), "pw").test_client()
    h = {"X-Device-Token": "tok"}
    assert c.get("/api/device/state").status_code == 401
    assert c.get("/api/sessions", headers=h).status_code == 401
    assert c.get("/api/device/state", headers=h).text == "1,0"
    assert c.post("/api/device/toggle", json={}, headers=h).text == "0,0"
    assert c.get("/api/control", headers=AUTH).json == {"monitoring": False}


def test_malpractice_register(client):
    sid = client.post("/api/sessions", json={"name": "Maths"}, headers=AUTH).json["id"]
    eid = client.post(f"/api/sessions/{sid}/events", json=EVENT, headers=AUTH).json["id"]
    url = f"/api/events/{eid}"
    assert client.get("/api/malpractice", headers=AUTH).json == []
    assert client.patch(url, json={"status": "confirmed"}, headers=AUTH).status_code == 400
    for _ in range(2):
        client.patch(url, json={"status": "confirmed", "roll_no": "=R7"}, headers=AUTH)
    assert len(client.get("/api/malpractice", headers=AUTH).json) == 1
    assert "'=R7" in client.get("/api/malpractice.csv", headers=AUTH).text
    client.delete(f"/api/sessions/{sid}", headers=AUTH)
    assert client.get("/api/malpractice", headers=AUTH).json[0]["exam"] == "Maths"


def test_students_and_manual_flag(client):
    s = {"roll_no": "CS/01", "name": "Asha"}
    assert client.post("/api/students", json=s, headers=AUTH).status_code == 204
    sid = client.post("/api/sessions", json={"name": "x"}, headers=AUTH).json["id"]
    url = f"/api/sessions/{sid}/manual"
    assert client.post(url, json={"roll_no": "no", "reason": "r"}, headers=AUTH).status_code == 400
    assert client.post(url, json={"roll_no": "CS/01", "reason": "chit"}, headers=AUTH).status_code == 201
    assert client.get(f"/api/sessions/{sid}/events", headers=AUTH).json[0]["roll_no"] == "CS/01"
    assert client.delete("/api/students/CS/01", headers=AUTH).status_code == 204


def test_api_keys(client):
    def make(scope):
        r = client.post("/api/keys", json={"label": "x", "scope": scope, "days": 1}, headers=AUTH)
        return {"X-API-Key": r.json["key"]}
    read, flag = make("read"), make("flag")
    assert client.get("/api/v1/register", headers=read).status_code == 200
    assert client.get("/api/v1/register", headers=flag).status_code == 403
    assert client.get("/api/keys", headers=read).status_code == 401
    client.post("/api/students", json={"roll_no": "1", "name": "A"}, headers=AUTH)
    client.post("/api/sessions", json={"name": "s"}, headers=AUTH)
    r = client.post("/api/v1/flags", json={"roll_no": "1", "reason": "r"}, headers=flag)
    assert r.status_code == 201
    for k in client.get("/api/keys", headers=AUTH).json["keys"]:
        client.delete(f"/api/keys/{k['id']}", headers=AUTH)
    assert client.get("/api/v1/register", headers=read).status_code == 401


def test_load_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KEEP", "shell")
    monkeypatch.setenv("NEW_ONE", "")
    monkeypatch.delenv("NEW_ONE")
    (tmp_path / ".env").write_text("KEEP=file\nNEW_ONE='v'\nEMPTY=\n")
    load_env(str(tmp_path / ".env"))
    assert (os.environ["KEEP"], os.environ["NEW_ONE"]) == ("shell", "v")
    assert "EMPTY" not in os.environ
