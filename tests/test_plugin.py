"""Runs real pytest sessions against a real local server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.fixture
def api(monkeypatch):
    """Counts the requests it gets, so that tests can prove nothing is sent twice."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.hits += 1
            if self.path == "/old":
                self.send_response(302)
                self.send_header("Location", "/users/7")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"plain" if self.path == "/text" else json.dumps(
                {"id": 7, "name": "Ana", "email": "a@x.test", "hit": self.server.hits}).encode()
            self.send_response(200)
            kind = "text/plain" if self.path == "/text" else "application/json"
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.hits = 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("API", server.url)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield server
    server.shutdown()
    server.server_close()


HEAD = "import os, pytest\nURL = os.environ['API']\n"


def run(pytester, source, *options):
    pytester.makepyfile(HEAD + source)
    done = pytester.runpytest_subprocess("--api-mutation", "--api-mutation-json=out.json", *options)
    path = pytester.path / "out.json"
    return done, json.loads(path.read_text()) if path.exists() else None


@pytest.mark.parametrize("library", ["requests", "httpx", "httpx2"])
def test_checked_present_and_missed_fields(pytester, api, library):
    done, out = run(pytester, f"""
import {library} as http
def test_user():
    reply = http.get(URL + "/users/7")
    assert reply.status_code == 200
    assert reply.json()["name"] == "Ana"
    assert "email" in reply.json()
""")
    done.assert_outcomes(passed=1)
    assert out["endpoints"] == {"GET /users/{id}": {
        "status code": "checked", "$.name": "checked", "$.email": "presence only",
        "$.id": "not checked", "$.hit": "not checked"}}
    assert out["blind_tests"] == {}
    assert api.hits == 1  # every extra run was a replay


def test_async_client(pytester, api):
    done, out = run(pytester, """
import asyncio, httpx
def test_user():
    async def go():
        async with httpx.AsyncClient() as client:
            return (await client.get(URL + "/users/7")).raise_for_status().json()
    assert asyncio.run(go())["id"] == 7
""")
    parts = out["endpoints"]["GET /users/{id}"]
    assert parts["$.id"] == parts["status code"] == "checked" and parts["$.name"] == "not checked"


def test_a_blind_test_is_named(pytester, api):
    done, out = run(pytester, """
import requests
def test_nothing():
    assert requests.get(URL + "/users/7") is not None
""")
    assert out["blind_tests"] == {"test_a_blind_test_is_named.py::test_nothing": 9}
    done.stdout.fnmatch_lines(["PASSES WHATEVER THE API RETURNS*test_nothing*"])
    assert done.ret == 0


def test_redirects_and_cookies_replay(pytester, api):
    done, out = run(pytester, """
import requests
def test_user():
    reply = requests.Session().get(URL + "/old")
    assert reply.history and reply.json()["id"] == 7
""")
    assert out["skipped"] == {} and api.hits == 2
    assert out["endpoints"]["GET /old"]["$.id"] == "checked"


def test_fixtures_keep_their_scope(pytester, api):
    done, out = run(pytester, """
import requests
events = []
@pytest.fixture(scope="module")
def shared():
    events.append("up")
    yield requests.get(URL + "/users/1").json()
    events.append("down")
@pytest.fixture
def own():
    events.append("own")
def test_one(shared, own):
    assert requests.get(URL + "/users/7").json()["id"] == 7
def test_two(shared):
    assert events.count("up") == 1 and events.count("down") == 0 and events.count("own") > 5
""")
    done.assert_outcomes(passed=2)
    assert list(out["endpoints"]) == ["GET /users/{id}"]
    assert api.hits == 2


def test_failing_and_skipped_tests_are_left_alone(pytester, api):
    done, out = run(pytester, """
import requests
def test_bad():
    assert requests.get(URL + "/users/7").json()["id"] == 8
@pytest.mark.xfail
def test_known():
    assert requests.get(URL + "/users/7").json()["id"] == 8
@pytest.mark.skip
def test_skip(): pass
""")
    done.assert_outcomes(failed=1, xfailed=1, skipped=1)
    assert out["total"] == 0 and api.hits == 2 and done.ret == 1


def test_a_test_that_cannot_be_replayed_is_reported(pytester, api):
    source = """
import requests, uuid
def test_new():
    assert requests.get(f"{URL}/users/{uuid.uuid4()}").json()["id"] == 7
"""
    done, out = run(pytester, source)
    assert out["total"] == 0 and len(out["skipped"]) == 1 and api.hits == 1
    done, out = run(pytester, source, "--api-mutation-live")
    assert out["endpoints"]["GET /users/{id}"]["$.id"] == "checked" and api.hits > 5


def test_teardown_errors_of_wide_fixtures_still_show(pytester, api):
    done, _ = run(pytester, """
@pytest.fixture(scope="module")
def shared():
    yield
    raise RuntimeError("late")
def test_one(shared): pass
""")
    done.assert_outcomes(passed=1, errors=1)


def test_mocked_responses_work(pytester, api):
    source = """
import requests, responses, httpx, respx
@responses.activate
def test_responses():
    responses.get("https://a.test/x", json={"a": 1, "b": 2})
    assert requests.get("https://a.test/x").json()["a"] == 1
def test_respx():
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://b.test/y").respond(json=[{"c": 1}])
        assert httpx.get("https://b.test/y").json()[0]["c"] == 1
"""
    done, out = run(pytester, source)
    done.assert_outcomes(passed=2)
    assert out["endpoints"]["GET /x"]["$.a"] == "checked"
    assert out["endpoints"]["GET /x"]["$.b"] == "not checked"
    # This mock insists on being called, which a replay does not do.
    assert list(out["skipped"]) == ["test_mocked_responses_work.py::test_respx"]
    done, out = run(pytester, source, "--api-mutation-live")
    assert out["endpoints"]["GET /y"]["$[].c"] == "checked" and out["skipped"] == {}


def test_fastapi_test_client(pytester, api):
    done, out = run(pytester, """
from fastapi import FastAPI
from fastapi.testclient import TestClient
app = FastAPI()
@app.get("/items/{n}")
def item(n: int): return {"n": n, "price": 5}
def test_item():
    assert TestClient(app).get("/items/3").json()["n"] == 3
""")
    assert out["endpoints"]["GET /items/{id}"] == {
        "$.n": "checked", "$.price": "not checked", "status code": "not checked"}


def test_unittest_classes(pytester, api):
    done, out = run(pytester, """
import requests, unittest
class TestUser(unittest.TestCase):
    def test_user(self):
        self.assertEqual(requests.get(URL + "/users/7").json()["id"], 7)
""")
    done.assert_outcomes(passed=1)
    assert out["endpoints"]["GET /users/{id}"]["$.id"] == "checked"


def test_xdist_workers_send_their_results(pytester, api):
    done, out = run(pytester, """
import requests
@pytest.mark.parametrize("n", range(4))
def test_user(n):
    assert requests.get(f"{URL}/users/{n}").json()["id"] == 7
""", "-n2")
    done.assert_outcomes(passed=4)
    assert out["endpoints"]["GET /users/{id}"]["$.id"] == "checked" and api.hits == 4


def test_fail_under_and_limit(pytester, api):
    source = """
import requests
def test_user():
    assert requests.get(URL + "/users/7").json()["id"] == 7
"""
    assert run(pytester, source, "--api-mutation-fail-under=20")[0].ret == 0
    assert run(pytester, source, "--api-mutation-fail-under=21")[0].ret == 1
    _, out = run(pytester, source, "--api-mutation-max=3")
    assert list(out["capped"].values()) == [6]


def test_text_responses_are_ignored(pytester, api):
    _, out = run(pytester, """
import requests
def test_text():
    assert requests.get(URL + "/text").text == "plain"
""")
    assert out["total"] == 0 and out["skipped"] == {} and api.hits == 1


def test_nothing_changes_without_the_option(pytester, api):
    pytester.makepyfile(HEAD + """
import requests
def test_user():
    assert requests.get(URL + "/users/7").json()["id"] == 7
    assert requests.Session.send.__module__ == "requests.sessions"
    assert not hasattr(requests.Session.send, "__wrapped__")
""")
    done = pytester.runpytest_subprocess()
    done.assert_outcomes(passed=1)
    done.stdout.no_fnmatch_line("*api mutation: what*")
    assert api.hits == 1


FLASK = """
from flask import Flask, jsonify, redirect
import requests
app = Flask(__name__)
@app.get("/items/<int:n>")
def item(n): return jsonify(n=n, price=5)
@app.get("/old")
def old(): return redirect("/items/3")
@app.get("/proxy")
def proxy(): return jsonify(name=requests.get(URL + "/users/7").json()["name"])
"""


def test_flask_test_client(pytester, api):
    _, out = run(pytester, FLASK + """
def test_item():
    assert app.test_client().get("/items/3").get_json()["n"] == 3
def test_redirect():
    assert app.test_client().get("/old", follow_redirects=True).json["price"] == 5
""")
    assert out["skipped"] == {}
    assert out["endpoints"]["GET /items/{id}"] == {
        "$.n": "checked", "$.price": "not checked", "status code": "not checked"}
    assert out["endpoints"]["GET /old"]["$.price"] == "checked"


def test_requests_made_inside_the_app(pytester, api):
    source = FLASK + """
def test_proxy():
    assert app.test_client().get("/proxy").json["name"] == "Ana"
"""
    _, out = run(pytester, source)
    assert out["endpoints"] == {"GET /proxy": {"$.name": "checked", "status code": "not checked"}}
    assert api.hits == 1
    _, out = run(pytester, source, "--api-mutation-live")
    assert out["endpoints"]["GET /users/{id}"]["$.name"] == "checked"


DJANGO = """
import asyncio, django
from django.conf import settings
if not settings.configured:
    settings.configure(ROOT_URLCONF=__name__, ALLOWED_HOSTS=["*"], SECRET_KEY="x", DATABASES={},
                       REST_FRAMEWORK={"DEFAULT_AUTHENTICATION_CLASSES": [], "UNAUTHENTICATED_USER": None})
    django.setup()
from django.http import JsonResponse
from django.test import AsyncClient, Client
from django.urls import path
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework.test import APIClient
def item(request, n): return JsonResponse({"n": n, "price": 5})
@api_view(["GET"])
def rest(request): return Response({"a": 1, "b": 2})
urlpatterns = [path("items/<int:n>", item), path("rest", rest)]
"""


def test_django_test_clients(pytester, api):
    done, out = run(pytester, DJANGO + """
def test_item():
    assert Client().get("/items/3").json()["n"] == 3
def test_async():
    assert asyncio.run(AsyncClient().get("/items/3")).json()["price"] == 5
def test_rest():
    assert APIClient().get("/rest").data["a"] == 1
""")
    done.assert_outcomes(passed=3)
    assert out["skipped"] == {}
    assert out["endpoints"] == {
        "GET /items/{id}": {"$.n": "checked", "$.price": "checked", "status code": "not checked"},
        "GET /rest": {"$.a": "checked", "$.b": "not checked", "status code": "not checked"}}
