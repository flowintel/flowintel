import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import httpx
import pytest
from flask import session
from flask.sessions import SecureCookieSessionInterface
from flask_login import current_user
from mcp.types import CallToolResult, TextContent

from app import db
from app.chatbot import chatbot_core as Chatbot
from app.db_class.db import Case, User
from app.tools import tools as SystemSettings


@pytest.fixture
def identities(app):
    with app.app_context():
        users = {key: User.query.filter_by(api_key=key + "_api_key").one() for key in ("editor", "admin")}
        now = datetime.now(timezone.utc)
        case = Case(title="PRIVATE ADMIN INVESTIGATION", description="Private evidence", is_private=True,
                    creation_date=now, last_modif=now)
        db.session.add(case)
        db.session.commit()
        return {"tokens": {key: user.get_id() for key, user in users.items()}, "case": case.id}


@pytest.fixture
def transport(app, monkeypatch):
    state = {"calls": [], "opened": [], "closed": [], "hold_editor": False, "hold_after": 0,
             "editor_initializations": 0, "failure": None, "hang": None,
             "editor_started": threading.Event(), "release_editor": threading.Event()}

    @asynccontextmanager
    async def stdio(params):
        identity = dict(params.env)
        state["opened"].append(identity)
        try:
            if state["failure"] == "stdio":
                raise RuntimeError("Synthetic transport failure")
            if state["hang"] == "stdio":
                await asyncio.Event().wait()
            yield identity, None
        finally:
            state["closed"].append(identity)

    class Session:
        def __init__(self, read, write):
            self.identity = read

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def initialize(self):
            if state["failure"] == "initialize":
                raise RuntimeError("Synthetic initialization failure")
            if state["hang"] == "initialize":
                await asyncio.Event().wait()
            if self.identity["FLOWINTEL_API_KEY"] == "editor_api_key":
                state["editor_initializations"] += 1
                if state["hold_editor"] and state["editor_initializations"] > state["hold_after"]:
                    state["editor_started"].set()
                    while not state["release_editor"].is_set():
                        await asyncio.sleep(0.001)

        async def call_tool(self, name, args):
            key = self.identity["FLOWINTEL_API_KEY"]
            state["calls"].append((key, name, args))
            if state["failure"] == "tool":
                raise RuntimeError("Synthetic tool failure")
            if state["hang"] == "tool":
                await asyncio.Event().wait()
            if name == "get_api_documentation":
                text = "API documentation"
            else:
                text = json.dumps(state.get("case_result", {"api_key": key}))
            return CallToolResult(content=[TextContent(type="text", text=text)])

    monkeypatch.setattr(Chatbot, "stdio_client", stdio)
    monkeypatch.setattr(Chatbot, "ClientSession", Session)
    yield state
    state["release_editor"].set()
    assert len(state["closed"]) == len(state["opened"])


def invoke(app, identities, who, docs=False):
    with app.test_request_context("/chatbot/ask"):
        session["_user_id"] = identities["tokens"][who]
        if docs:
            return asyncio.run(Chatbot.get_docs_wrapper())
        return asyncio.run(Chatbot.call_api_wrapper("GET", f"/case/{identities['case']}"))


@pytest.fixture
def ollama_http(monkeypatch):
    client_class = httpx.AsyncClient

    def configure(handler):
        def client(**kwargs):
            return client_class(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(Chatbot.httpx, "AsyncClient", client)

    return configure


def ollama_tool_call(name, **arguments):
    return {"function": {"name": name, "arguments": arguments}}


def streamed_ollama(*chunks):
    return httpx.Response(200, content='\n'.join(json.dumps(chunk) for chunk in chunks) + '\n',
                          headers={"Content-Type": "application/x-ndjson"})


@pytest.fixture
def chatbot_browser(app, identities, monkeypatch):
    from app.chatbot.chatbot import chatbot_blueprint

    if "chatbot" not in app.blueprints:
        app.register_blueprint(chatbot_blueprint, url_prefix="/chatbot")
    monkeypatch.setattr(app, "session_interface", SecureCookieSessionInterface())
    monkeypatch.setitem(app.config, "SESSION_REDIS", None)
    monkeypatch.setitem(app.config, "ENABLE_CHATBOT", True)
    client = app.test_client()
    with client.session_transaction() as browser_session:
        browser_session["_user_id"] = identities["tokens"]["editor"]
    return client


def read_chat_events(response):
    assert response.status_code == 200 and response.mimetype == 'application/x-ndjson'
    return [json.loads(line) for line in response.get_data(as_text=True).splitlines()]


def test_streamed_case_chat_persists_sources_and_replays_completed_turn(chatbot_browser, identities, transport, ollama_http):
    case = {"id": identities["case"], "title": "Unexpected sign-in", "description": "Revoked the sessions"}
    page = chatbot_browser.get(f"/chatbot/?case_id={case['id']}")
    assert page.status_code == 200 and f'data-case-id="{case["id"]}"'.encode() in page.data
    transport["case_result"] = case
    requests = []

    def generate(request):
        payload = json.loads(request.content)
        requests.append(payload)
        assert payload["stream"] is True and "tools" not in payload
        assert "Revoked the sessions" in payload["messages"][-1]["content"]
        return streamed_ollama({"message": {"thinking": "private reasoning"}},
                               {"message": {"content": "Revoked "}},
                               {"message": {"content": "the sessions."}, "done": True})

    ollama_http(generate)
    data = {"message": "Summarize this case", "case_id": case["id"], "client_message_id": "a" * 32}
    headers = {"Accept": "application/x-ndjson"}
    events = read_chat_events(chatbot_browser.post('/chatbot/ask', json=data, headers=headers))
    assert [event["event"] for event in events] == ['started', 'progress', 'progress', 'delta', 'delta', 'done']
    assert events[0]["case_id"] == case["id"]
    assert "private reasoning" not in str(events)
    answer = events[-1]["assistant"]
    assert answer["content"] == "Revoked the sessions."
    assert answer["sources"] == [{"url": f"/case/{case['id']}", "label": f"Case #{case['id']} · Unexpected sign-in"}]
    reread = read_chat_events(chatbot_browser.post('/chatbot/ask', json=data, headers=headers))
    assert [event["event"] for event in reread] == ['started', 'done']
    assert reread[-1]["assistant"] == answer
    assert len(requests) == 1 and len(transport["calls"]) == 1
    conversations = chatbot_browser.get('/chatbot/conversations').json
    assert conversations[0]["message_count"] == 2 and conversations[0]["case_id"] == case["id"]
    detail = chatbot_browser.get(f"/chatbot/conversation/{conversations[0]['id']}").json
    assert detail["messages"] == [events[0]["message"], answer]


def test_interrupted_stream_retries_existing_turn(chatbot_browser, ollama_http):
    attempt = 0

    def generate(request):
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            return streamed_ollama({"message": {"content": "Unfinished"}})
        return streamed_ollama({"message": {"content": "Complete"}, "done": True})

    ollama_http(generate)
    data = {"message": "Hello", "client_message_id": "b" * 32}
    headers = {"Accept": "application/x-ndjson"}
    first = read_chat_events(chatbot_browser.post('/chatbot/ask', json=data, headers=headers))
    assert first[-1]["code"] == 'interrupted_reply'
    url = f"/chatbot/conversation/{first[0]['conversation_id']}"
    assert [item["role"] for item in chatbot_browser.get(url).json["messages"]] == ['user']
    second = read_chat_events(chatbot_browser.post('/chatbot/ask', json=data, headers=headers))
    assert second[0]["message"]["id"] == first[0]["message"]["id"]
    assert second[-1]["assistant"]["content"] == 'Complete'
    assert [item["role"] for item in chatbot_browser.get(url).json["messages"]] == ['user', 'assistant']


def test_disconnect_releases_turn_for_a_retry(chatbot_browser, ollama_http):
    headers = {"Accept": "application/x-ndjson"}
    data = {"message": "Hello", "client_message_id": "c" * 32}
    first = chatbot_browser.post('/chatbot/ask', json=data, headers=headers, buffered=False)
    started = json.loads(next(iter(first.response)))
    first.close()

    ollama_http(lambda request: streamed_ollama({"message": {"content": "Recovered"}, "done": True}))
    retry = read_chat_events(chatbot_browser.post('/chatbot/ask', json=data, headers=headers))
    assert retry[0]["message"]["id"] == started["message"]["id"]
    assert retry[-1]["assistant"]["content"] == 'Recovered'


def test_history_and_source_context_are_bounded():
    from app.chatbot.chatbot_context import MAX_HISTORY_CHARS, MAX_HISTORY_MESSAGES, recent_messages, record_sources

    history = [{"role": "user", "content": f"{i}:" + "x" * 2000} for i in range(100)]
    recent = recent_messages(history)
    assert len(recent) <= MAX_HISTORY_MESSAGES
    assert sum(len(message["content"]) for message in recent) <= MAX_HISTORY_CHARS
    assert recent[-1] == history[-1]
    assert "truncated" in recent[0]["content"]
    sources = {}
    record_sources(sources, "GET", "/case/96/tasks", '[{"id":7,"case_id":96,"title":"Audit logs"}]')
    record_sources(sources, "GET", "/case/96/all_notes", '{"notes":[{"text":"Evidence"}]}')
    record_sources(sources, "GET", "/task/7/get_note?note_id=5", '{"case_id":96,"task_id":7,"note":"Evidence"}')
    record_sources(sources, "GET", "/case/97", '{"error":"access denied"}')
    assert sources == {
        "/case/96?task=7": "Task #7 · Audit logs", "/case/96?tasks=tasks-notes": "Task notes for case #96",
        "/case/96?task=7&task_tab_7=notes": "Notes for task #7",
    }


@pytest.mark.parametrize("editor_docs,admin_docs", [(False, False), (True, False), (False, True), (True, True)])
def test_overlapping_tools_keep_their_authenticated_identity(app, identities, transport, editor_docs, admin_docs):
    transport["hold_editor"] = True
    results, errors = {}, []

    def run(who, docs):
        try:
            results[who] = invoke(app, identities, who, docs)
        except Exception as error:
            errors.append(error)

    editor = threading.Thread(target=run, args=("editor", editor_docs))
    admin = threading.Thread(target=run, args=("admin", admin_docs))
    editor.start()
    try:
        assert transport["editor_started"].wait(5)
        admin.start()
        admin.join(timeout=10)
        assert not admin.is_alive()
    finally:
        transport["release_editor"].set()
        editor.join(timeout=10)
    assert not editor.is_alive() and not errors
    assert Counter(call[0] for call in transport["calls"]) == Counter({"editor_api_key": 1, "admin_api_key": 1})
    if not editor_docs:
        with app.test_client() as client:
            response = client.get(f"/api/case/{identities['case']}",
                                  headers={"X-API-KEY": json.loads(results["editor"])["api_key"]})
            assert response.status_code == 403
            assert "PRIVATE ADMIN INVESTIGATION" not in response.get_data(as_text=True)
    if not admin_docs:
        assert json.loads(results["admin"])["api_key"] == "admin_api_key"


def test_authorized_single_tool_uses_browser_identity(app, identities, transport):
    result = invoke(app, identities, "admin")
    with app.test_client() as client:
        response = client.get(f"/api/case/{identities['case']}",
                              headers={"X-API-KEY": json.loads(result)["api_key"]})
        assert response.status_code == 200
        assert response.json["title"] == "PRIVATE ADMIN INVESTIGATION"
    assert transport["calls"] == [
        ("admin_api_key", "call_flowintel_api", {"method": "GET", "path": f"/case/{identities['case']}"})
    ]


@pytest.mark.parametrize("credential", [None, "ambient-admin-key"])
def test_tools_do_not_change_parent_process_credentials(app, identities, transport, monkeypatch, credential):
    if credential:
        monkeypatch.setenv("FLOWINTEL_API_KEY", credential)
    else:
        monkeypatch.delenv("FLOWINTEL_API_KEY", raising=False)
    invoke(app, identities, "editor")
    invoke(app, identities, "admin", docs=True)
    assert os.environ.get("FLOWINTEL_API_KEY") == credential
    assert [env["FLOWINTEL_API_KEY"] for env in transport["opened"]] == ["editor_api_key", "admin_api_key"]


@pytest.mark.parametrize("invalid", ["anonymous", "numeric", "bad_token", "deleted", "password_changed", "missing_key"])
def test_invalid_identity_cannot_fall_back_to_ambient_credentials(app, identities, transport, monkeypatch, invalid):
    monkeypatch.setenv("FLOWINTEL_API_KEY", "ambient-admin-key")
    with app.test_request_context("/chatbot/ask"):
        if invalid != "anonymous":
            session["_user_id"] = identities["tokens"]["editor"]
        if invalid == "numeric":
            session["_user_id"] = identities["tokens"]["editor"].split(":")[0]
        elif invalid == "bad_token":
            session["_user_id"] = "2:" + "0" * 64
        elif invalid in {"deleted", "password_changed", "missing_key"}:
            user = User.query.filter_by(api_key="editor_api_key").one()
            if invalid == "deleted":
                db.session.delete(user)
            elif invalid == "password_changed":
                user.password_hash = "Changed password invalidates the login"
            else:
                user.api_key = None
            db.session.commit()
        for tool in (lambda: Chatbot.call_api_wrapper("GET", "/case/all"), Chatbot.get_docs_wrapper):
            with pytest.raises(RuntimeError, match="identity is unavailable"):
                asyncio.run(tool())
    assert transport["opened"] == []
    assert os.environ["FLOWINTEL_API_KEY"] == "ambient-admin-key"


def test_detached_user_and_key_rotation_keep_current_identity(app, identities, transport):
    with app.test_request_context("/chatbot/ask"):
        session["_user_id"] = identities["tokens"]["editor"]
        assert current_user.id
        db.session.remove()
        asyncio.run(Chatbot.get_docs_wrapper())
        user = User.query.filter_by(api_key="editor_api_key").one()
        user.api_key = "rotated-editor-key"
        db.session.commit()
        db.session.remove()
        asyncio.run(Chatbot.call_api_wrapper("GET", "/case/all"))
    assert [call[0] for call in transport["calls"]] == ["editor_api_key", "rotated-editor-key"]


@pytest.mark.parametrize("stage", ["stdio", "initialize", "tool"])
def test_failed_tool_closes_its_transport_and_does_not_poison_next_user(app, identities, transport, stage):
    transport["failure"] = stage
    with pytest.raises(RuntimeError, match="Synthetic"):
        invoke(app, identities, "admin")
    assert len(transport["closed"]) == 1
    transport["failure"] = None
    invoke(app, identities, "editor")
    assert transport["calls"][-1][0] == "editor_api_key"


@pytest.mark.parametrize("stage", ["stdio", "initialize", "tool"])
def test_timeout_closes_only_its_owned_transport(app, identities, transport, monkeypatch, stage):
    transport["hang"] = stage
    original_wait = asyncio.wait_for
    original_timeout = asyncio.timeout

    async def short_wait(awaitable, timeout):
        return await original_wait(awaitable, timeout=0.01)

    monkeypatch.setattr(Chatbot.asyncio, "wait_for", short_wait)
    monkeypatch.setattr(Chatbot.asyncio, "timeout", lambda delay: original_timeout(0.01))
    with pytest.raises(TimeoutError):
        invoke(app, identities, "admin")
    assert len(transport["closed"]) == 1
    transport["hang"] = None
    invoke(app, identities, "editor", docs=True)
    assert transport["calls"][-1][0] == "editor_api_key"


def test_tool_calls_use_the_current_timeout(app, identities, transport, monkeypatch):
    timeouts = []
    original_wait = asyncio.wait_for

    async def record_timeout(awaitable, timeout):
        timeouts.append(timeout)
        return await original_wait(awaitable, timeout)

    monkeypatch.setattr(Chatbot.asyncio, "wait_for", record_timeout)
    monkeypatch.setitem(app.config, "CHATBOT_TOOL_TIMEOUT", 30)
    invoke(app, identities, "admin")
    monkeypatch.setitem(app.config, "CHATBOT_TOOL_TIMEOUT", 75)
    invoke(app, identities, "admin", docs=True)

    assert timeouts == [30, 75]


def test_system_settings_save_tool_timeout_to_existing_config(app, client, identities, tmp_path, monkeypatch):
    monkeypatch.setitem(app.config, "CHATBOT_TOOL_TIMEOUT", 30)
    config = tmp_path / "conf" / "config.py"
    config.parent.mkdir()
    original = "class Config():\n    ENABLE_CHATBOT = False\n"
    config.write_text(original)
    monkeypatch.setattr(SystemSettings, "Path", lambda path: tmp_path / "app" / "tools" / Path(path).name)
    with client.session_transaction() as session_data:
        session_data["_user_id"] = identities["tokens"]["admin"]

    settings = client.get("/tools/system_settings")
    assert settings.status_code == 200
    assert b"chatbot_tool_timeout: 30," in settings.data

    endpoint = "/tools/system_settings/save"
    for invalid in (0, -1, 2.5, True, "", None):
        response = client.post(endpoint, json={"key": "chatbot_tool_timeout", "value": invalid})
        assert response.status_code == 400
    assert config.read_text() == original

    for timeout in (75, 90):
        response = client.post(endpoint, json={"key": "chatbot_tool_timeout", "value": timeout})
        assert response.status_code == 200
        assert app.config["CHATBOT_TOOL_TIMEOUT"] == timeout
        assert config.read_text() == f"{original}    CHATBOT_TOOL_TIMEOUT = {timeout}\n"


def test_system_settings_renders_and_saves_mermaid_export(app, client, identities, tmp_path, monkeypatch):
    with client.session_transaction() as session_data:
        session_data["_user_id"] = identities["tokens"]["admin"]
    monkeypatch.setitem(app.config, "ENABLE_MERMAID_EXPORT", True)
    config = tmp_path / "conf" / "config.py"
    config.parent.mkdir()
    config.write_text("class Config():\n    ENABLE_MERMAID_EXPORT = True\n")
    monkeypatch.setattr(SystemSettings, "Path", lambda path: tmp_path / "app" / "tools" / Path(path).name)

    settings = client.get("/tools/system_settings")
    assert settings.status_code == 200
    assert b"enable_mermaid_export: true," in settings.data

    result = client.post("/tools/system_settings/save", json={"key": "enable_mermaid_export", "value": False})
    assert result.status_code == 200
    assert app.config["ENABLE_MERMAID_EXPORT"] is False
    assert "ENABLE_MERMAID_EXPORT = False" in config.read_text()


@pytest.mark.parametrize("method,path", [
    ("GET", "/admin/users"), ("GET", "/case/1/delete"), ("POST", "/case/create"),
    ("GET", "https://attacker.invalid/case/all"), ("GET", "/case/%31"),
    ("GET", "/case/../admin/users"), ("GET", "/case/all#fragment"),
])
def test_existing_tool_restrictions_refuse_before_opening_transport(app, transport, monkeypatch, method, path):
    monkeypatch.setattr(Chatbot.ConfigModule, "CHATBOT_ALLOW_WRITES", False, raising=False)
    with app.test_request_context("/chatbot/ask"):
        assert asyncio.run(Chatbot.call_api_wrapper(method, path)).startswith("Refused:")
    assert not transport["opened"]


def test_explicit_writes_keep_actor_and_admin_endpoints_remain_blocked(app, identities, transport, monkeypatch):
    monkeypatch.setattr(Chatbot.ConfigModule, "CHATBOT_ALLOW_WRITES", True, raising=False)
    with app.test_request_context("/chatbot/ask"):
        session["_user_id"] = identities["tokens"]["editor"]
        result = asyncio.run(Chatbot.call_api_wrapper("POST", "/api/case/create", {"api_key": "admin_api_key", "title": "Case"}))
        assert json.loads(result)["api_key"] == "editor_api_key"
        assert asyncio.run(Chatbot.call_api_wrapper("POST", "/api/admin/add_user", {})).startswith("Refused:")
    assert len(transport["calls"]) == 1
    assert transport["calls"][0][2] == {
        "method": "POST", "path": "/case/create", "body": {"api_key": "admin_api_key", "title": "Case"}
    }


def test_ask_route_keeps_browser_identity_after_session_removal(app, identities, transport, monkeypatch, ollama_http):
    from app.chatbot.chatbot import chatbot_blueprint
    from app.db_class.db import ChatConversation, ChatMessage

    if "chatbot" not in app.blueprints:
        app.register_blueprint(chatbot_blueprint, url_prefix="/chatbot")
    monkeypatch.setattr(app, "session_interface", SecureCookieSessionInterface())
    monkeypatch.setitem(app.config, "SESSION_REDIS", None)
    monkeypatch.setitem(app.config, "ENABLE_CHATBOT", True)

    def generate(request):
        payload = json.loads(request.content)
        assert payload["stream"] is False
        assert {tool["function"]["name"] for tool in payload["tools"]} == {
            "get_api_documentation", "call_flowintel_api",
        }
        last = payload["messages"][-1]
        if last["role"] == "tool":
            assert last["tool_name"] == "call_flowintel_api"
            reply = {"content": last["content"]}
        else:
            reply = {"tool_calls": [ollama_tool_call("call_flowintel_api", method="GET", path=f"/case/{identities['case']}")]}
        return httpx.Response(200, json={"message": reply})

    ollama_http(generate)
    with app.test_client() as client:
        with client.session_transaction() as browser_session:
            browser_session["_user_id"] = identities["tokens"]["editor"]
            browser_session["_fresh"] = True
        response = client.post("/chatbot/ask", headers={"X-API-KEY": "admin_api_key"}, json={
            "message": f"Summarize case {identities['case']} and list its open tasks",
            "user_id": 1, "api_key": "admin_api_key",
        })
        assert response.status_code == 200
        assert json.loads(response.json["response"])["api_key"] == "editor_api_key"
        conversation_id = response.json["conversation_id"]
        history = client.get(f"/chatbot/conversation/{conversation_id}")
        assert [message["role"] for message in history.json["messages"]] == ["user", "assistant"]
    assert all(call[0] == "editor_api_key" for call in transport["calls"])
    with app.app_context():
        assert ChatConversation.query.count() == 1 and ChatMessage.query.count() == 2


@pytest.mark.parametrize(("status", "detail", "error"), [
    (404, "model not found", "Ollama returned HTTP 404: model not found"),
    (400, "model does not support tools", "does not support tool calling"),
    (500, "llama-server error loading model", "Ollama could not load test-model"),
])
def test_generation_reports_ollama_errors(app, ollama_http, status, detail, error):
    ollama_http(lambda request: httpx.Response(status, json={"error": detail}))

    with app.app_context(), pytest.raises(RuntimeError, match=error):
        Chatbot.get_chatbot_response("Find my active cases", model="test-model")


def test_case_summary_uses_one_ollama_request_after_mcp_lookup(app, identities, transport, monkeypatch, ollama_http):
    case = {"id": identities["case"], "title": "Unexpected sign-in", "description": "Revoked the sessions"}
    transport["case_result"] = case
    monkeypatch.setattr(Chatbot.ConfigModule, "OLLAMA_URL", "http://ollama.test/proxy/")
    monkeypatch.setattr(Chatbot.ConfigModule, "OLLAMA_KEY", "test-bearer-token")
    history = [
        {"role": "user", "content": "Use bullet points"},
        {"role": "assistant", "content": "Understood"},
    ]
    requests = []

    def generate(request):
        assert str(request.url) == "http://ollama.test/proxy/api/chat"
        assert request.headers["authorization"] == "Bearer test-bearer-token"
        assert transport["calls"] == [
            ("editor_api_key", "call_flowintel_api", {"method": "GET", "path": f"/case/{case['id']}"}),
        ]
        payload = json.loads(request.content)
        requests.append(payload)
        assert payload["model"] == "library/example:8b"
        assert "tools" not in payload
        assert payload["messages"][1:-1] == history
        prompt = payload["messages"][-1]["content"]
        assert "Revoked the sessions" in prompt
        return httpx.Response(200, json={"message": {"content": "The analyst revoked the sessions."}})

    ollama_http(generate)
    question = (
        f"Summarize case {case['id']} in three short bullets: trigger, containment, and next step. "
        "Use only facts from the case record."
    )
    with app.test_request_context("/chatbot/ask"):
        session["_user_id"] = identities["tokens"]["editor"]
        answer, model = Chatbot.get_chatbot_response(question, history=history, model="library/example:8b")
    assert answer == "The analyst revoked the sessions."
    assert model == "library/example:8b"
    assert len(requests) == 1


def test_case_summary_reports_failed_lookup_without_asking_model(app, identities, transport, ollama_http):
    transport["case_result"] = {"error": "403 Forbidden"}
    ollama_http(lambda request: pytest.fail("Ollama received an unavailable case"))

    with app.test_request_context("/chatbot/ask"):
        session["_user_id"] = identities["tokens"]["editor"]
        answer, _ = Chatbot.get_chatbot_response(f"Summarize case {identities['case']}")
    assert "couldn't retrieve case" in answer
    assert len(transport["calls"]) == 1


def test_ask_times_out_and_cancels_the_generation(app, identities, monkeypatch):
    from app.chatbot.chatbot import chatbot_blueprint
    from app.db_class.db import ChatMessage

    if "chatbot" not in app.blueprints:
        app.register_blueprint(chatbot_blueprint, url_prefix="/chatbot")
    monkeypatch.setitem(app.config, "ENABLE_CHATBOT", True)
    monkeypatch.setattr(Chatbot, "GENERATION_TIMEOUT_SECONDS", 0.05)
    cleaned_up = threading.Event()

    async def generate(client, model, messages, *, tools=None):
        try:
            await asyncio.Event().wait()
        finally:
            cleaned_up.set()

    monkeypatch.setattr(Chatbot, "_ollama_chat", generate)
    with app.test_client() as client:
        with client.session_transaction() as browser_session:
            browser_session["_user_id"] = identities["tokens"]["editor"]
        response = client.post("/chatbot/ask", json={"message": "Slow question"})
    assert response.status_code == 504
    assert "generation timed out" in response.json["error"]
    assert cleaned_up.is_set()
    with app.app_context():
        assert [message.role for message in ChatMessage.query.all()] == ["user"]


def test_stop_cancels_only_the_named_generation(app, identities, monkeypatch):
    from app.chatbot.chatbot import chatbot_blueprint

    if "chatbot" not in app.blueprints:
        app.register_blueprint(chatbot_blueprint, url_prefix="/chatbot")
    monkeypatch.setattr(app, "session_interface", SecureCookieSessionInterface())
    monkeypatch.setitem(app.config, "ENABLE_CHATBOT", True)
    started = threading.Event()
    cleaned_up = threading.Event()
    stop_keys = set()

    def set_stop(key, value, *, ex):
        assert ex > 0
        stop_keys.add(key)

    monkeypatch.setitem(app.config, "SESSION_REDIS", SimpleNamespace(exists=stop_keys.__contains__, set=set_stop))

    async def generate(client, model, messages, *, tools=None):
        if messages[-1]["content"] == "Slow question":
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned_up.set()
        return {"content": "Completed"}

    monkeypatch.setattr(Chatbot, "_ollama_chat", generate)
    request_id = "a" * 32
    result = {}

    def ask():
        with app.test_client() as client:
            with client.session_transaction() as browser_session:
                browser_session["_user_id"] = identities["tokens"]["editor"]
            result["response"] = client.post(
                "/chatbot/ask", json={"message": "Slow question", "request_id": request_id}
            )

    worker = threading.Thread(target=ask, daemon=True)
    worker.start()
    try:
        assert started.wait(5)
        with app.test_client() as admin_client:
            with admin_client.session_transaction() as browser_session:
                browser_session["_user_id"] = identities["tokens"]["admin"]
            assert admin_client.post("/chatbot/stop", json={"request_id": request_id}).status_code == 202
        with app.test_client() as editor_client:
            with editor_client.session_transaction() as browser_session:
                browser_session["_user_id"] = identities["tokens"]["editor"]
            assert editor_client.post("/chatbot/stop", json={}).status_code == 400
            assert editor_client.post("/chatbot/stop", json={"request_id": "b" * 32}).status_code == 202
            assert not cleaned_up.wait(0.6)
            assert editor_client.post("/chatbot/stop", json={"request_id": request_id}).status_code == 202
        worker.join(5)
        assert cleaned_up.is_set()
        assert result["response"].status_code == 409
    finally:
        if worker.is_alive():
            with app.app_context():
                with app.test_request_context():
                    session["_user_id"] = identities["tokens"]["editor"]
                    Chatbot.cancel_current_generation(current_user.id, request_id)
            worker.join(5)


@pytest.mark.parametrize("who", ["editor", "admin"])
def test_real_stdio_transport_keeps_explicit_child_identity(app, identities, monkeypatch, who):
    # Exercise the installed MCP client/stdio lifecycle without an LLM or network service.
    server_source = '''
import os
from mcp.server.fastmcp import FastMCP
server = FastMCP("Identity test")
@server.tool()
def call_flowintel_api(method: str, path: str, body: dict | None = None) -> str:
    return os.environ["FLOWINTEL_API_KEY"]
server.run(transport="stdio")
'''
    parameters = Chatbot.StdioServerParameters

    def test_server(command, args, env):
        return parameters(command=sys.executable, args=["-c", server_source], env=env)

    monkeypatch.setattr(Chatbot, "StdioServerParameters", test_server)
    monkeypatch.setenv("FLOWINTEL_API_KEY", "ambient-wrong-key")
    result = invoke(app, identities, who)
    assert who + "_api_key" in result
    assert "ambient-wrong-key" not in result
    assert os.environ["FLOWINTEL_API_KEY"] == "ambient-wrong-key"


def test_ollama_tool_dispatch_keeps_concurrent_api_identities(app, identities, transport, ollama_http):
    def generate(request):
        messages = json.loads(request.content)["messages"]
        tool_outputs = [message for message in messages if message["role"] == "tool"]
        if not tool_outputs:
            reply = {"tool_calls": [ollama_tool_call("get_api_documentation")]}
        elif len(tool_outputs) == 1:
            reply = {"tool_calls": [ollama_tool_call(
                "call_flowintel_api", method="GET", path=f"/case/{identities['case']}", body=None,
            )]}
        else:
            reply = {"content": tool_outputs[-1]["content"]}
        return httpx.Response(200, json={"message": reply})

    ollama_http(generate)
    transport["hold_editor"] = True
    transport["hold_after"] = 1
    results, errors = {}, []

    def run(who):
        try:
            with app.test_request_context("/chatbot/ask"):
                session["_user_id"] = identities["tokens"][who]
                results[who] = Chatbot.get_chatbot_response("Read this case", user_id=who)[0]
        except Exception as error:
            errors.append(error)

    editor = threading.Thread(target=run, args=("editor",))
    admin = threading.Thread(target=run, args=("admin",))
    editor.start()
    try:
        assert transport["editor_started"].wait(5)
        admin.start()
        admin.join(timeout=10)
        assert not admin.is_alive()
    finally:
        transport["release_editor"].set()
        editor.join(timeout=10)
    assert not editor.is_alive() and not errors
    assert "editor_api_key" in results["editor"] and "admin_api_key" not in results["editor"]
    assert "admin_api_key" in results["admin"] and "editor_api_key" not in results["admin"]
    assert Counter(call[0] for call in transport["calls"]) == Counter({"editor_api_key": 2, "admin_api_key": 2})


def test_real_stdio_tool_timeout_terminates_child(app, identities, monkeypatch):
    from mcp.client import stdio as Stdio

    source = '''
import asyncio
from mcp.server.fastmcp import FastMCP
server = FastMCP("Timeout test")
@server.tool()
async def call_flowintel_api(method: str, path: str, body: dict | None = None) -> str:
    await asyncio.Event().wait()
server.run(transport="stdio")
'''
    parameters = Chatbot.StdioServerParameters
    monkeypatch.setattr(Chatbot, "StdioServerParameters", lambda command, args, env:
                        parameters(command=sys.executable, args=["-c", source], env=env))
    original_create = Stdio._create_platform_compatible_process
    children = []

    async def create_child(*args, **kwargs):
        child = await original_create(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(Stdio, "_create_platform_compatible_process", create_child)
    monkeypatch.setitem(app.config, "CHATBOT_TOOL_TIMEOUT", 1)
    with pytest.raises(Exception) as caught:
        invoke(app, identities, "editor")

    def contains_timeout(error):
        return isinstance(error, TimeoutError) or (
            isinstance(error, BaseExceptionGroup) and any(contains_timeout(child) for child in error.exceptions))

    assert contains_timeout(caught.value)
    assert children and all(child.returncode is not None for child in children)
