"""Records the responses a test receives, then plays them back with one fault.

The patches sit on Session.send (requests), Client.send (httpx and httpx2), and the test
clients of Django and Flask. All of these are above the transport, so real responses and
mocked ones look alike.
"""

import copy
import functools
import importlib
import json
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from .faults import STATUS, Fault

OFF, RECORD, REPLAY, LIVE = "off", "record", "replay", "live"
# The library whose call is running, so that the calls it makes for redirects are not counted.
_inside = ContextVar("pytest_api_mutation_inside", default="")


class NotRecorded(Exception):
    """In replay, the test sent a request that it did not send the first time."""


@dataclass
class Entry:
    method: str
    url: str
    response: Any
    data: Any  # the decoded JSON, or None when the response is not JSON
    is_json: bool
    in_test: bool  # received by the test itself, not by a fixture


@dataclass
class Tape:
    mode: str = OFF
    entries: list[Entry] = field(default_factory=list)
    in_test: bool = False
    fault: Fault | None = None
    target: int = -1  # which response to damage: an entry (replay) or a position (live)
    used: list[int] = field(default_factory=list)
    calls: int = 0  # responses received by the test itself so far

    def start(self, mode: str, fault: Fault | None = None, target: int = -1) -> None:
        self.mode, self.fault, self.target = mode, fault, target
        self.used, self.calls, self.in_test = [], 0, False
        if mode == RECORD:
            self.entries = []

    def keep(self, method: str, url: str, response: Any) -> None:
        try:
            kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if kind != "application/json" and not kind.endswith("+json"):
                raise ValueError
            data, is_json = json.loads(_body(response)), True
        except ValueError:
            data, is_json = None, False
        self.entries.append(Entry(method, url, _copy(response), data, is_json, self.in_test))

    def next(self, method: str, url: str) -> Any:
        """The first unused recording of this request, with the fault if it is the target."""
        for number, entry in enumerate(self.entries):
            if number not in self.used and (entry.method, entry.url) == (method, url):
                self.used.append(number)
                hit = number == self.target
                return _damaged(entry.response, self.fault) if hit else _copy(entry.response)
        raise NotRecorded(f"{method} {url}")

    def after_live(self, response: Any) -> Any:
        if not self.in_test:
            return response
        self.calls += 1
        return _damaged(response, self.fault) if self.calls - 1 == self.target else response


def _family(response: Any) -> str:
    """requests, werkzeug (Flask), django or httpx."""
    modules = {cls.__module__.split(".")[0] for cls in type(response).__mro__}
    return next((name for name in ("requests", "werkzeug", "django") if name in modules), "httpx")


def _body(response: Any) -> bytes:
    return response.get_data() if _family(response) == "werkzeug" else response.content


def _copy(response: Any) -> Any:
    return _with(response, response.status_code, _body(response))


def _with(response: Any, status: int, content: bytes) -> Any:
    """A copy of any kind of response, with this status and body."""
    family = _family(response)
    if family == "httpx":
        return _rebuild(response, status, content)
    if family == "werkzeug":
        headers = [(k, v) for k, v in response.headers if k.lower() != "content-length"]
        return type(response)([content], status, headers, request=response.request,
                              history=response.history)
    if family == "requests":
        new = copy.copy(response)
        if status != response.status_code:
            new.status_code, new.reason = status, "Internal Server Error"
        if content != response.content:
            new._content, new.encoding = content, "utf-8"
            new.headers["Content-Length"] = str(len(content))
        return new
    # Django and Django REST framework leave details out of a normal copy.
    new = object.__new__(type(response))
    new.__dict__.update(response.__dict__)
    new.headers = copy.copy(response.headers)
    new.status_code, new.content = status, content
    new.__dict__.pop("_json", None)
    new.json = functools.partial(response.client._parse_json, new)
    return new


def _rebuild(response: Any, status: int, content: bytes) -> Any:
    """A fresh httpx response with the same details and a new body."""
    skip = {"content-length", "content-encoding", "transfer-encoding"}
    headers = [(k, v) for k, v in response.headers.multi_items() if k.lower() not in skip]
    extensions = {k: v for k, v in response.extensions.items() if k == "http_version"}
    new = type(response)(status, headers=headers, content=content, request=response.request,
                         extensions=extensions, history=list(response.history))
    try:
        new.elapsed = response.elapsed
    except RuntimeError:
        pass  # a mocked response may have no timing
    return new


def _damaged(response: Any, fault: Fault | None) -> Any:
    if fault is None:
        return _copy(response)
    status = 500 if fault.kind == STATUS else response.status_code
    try:
        content = json.dumps(fault.apply(json.loads(_body(response)))).encode()
    except ValueError:
        content = _body(response)
    new = _with(response, status, content)
    if _family(response) == "django" and hasattr(response, "data"):
        new.data = fault.apply(response.data)  # Django REST framework keeps a parsed copy
    return new


class Patches:
    """Wraps the send methods while the plugin is active."""

    def __init__(self, tape: Tape) -> None:
        self.tape = tape
        self.undo: list[tuple[type, str, Any]] = []

    def install(self) -> None:
        requests = _import("requests")
        if requests:
            self._wrap(requests.Session, _requests_send(self.tape, requests))
        for name in ("httpx", "httpx2"):
            httpx = _import(name)
            if httpx:
                self._wrap(httpx.Client, _httpx_send(self.tape))
                self._wrap(httpx.AsyncClient, _httpx_async_send(self.tape))
        werkzeug = _import("werkzeug.test")
        if werkzeug:
            self._wrap(werkzeug.Client, _werkzeug_open(self.tape, werkzeug), "open")
        django = _import("django.test.client")
        if django:
            self._wrap(django.Client, _django_request(self.tape), "request")
            self._wrap(django.AsyncClient, _django_async_request(self.tape), "request")

    def _wrap(self, owner: type, make: Any, name: str = "send") -> None:
        original = getattr(owner, name)
        self.undo.append((owner, name, original))
        setattr(owner, name, functools.wraps(original)(make(original)))

    def remove(self) -> None:
        while self.undo:
            setattr(*self.undo.pop())


def _import(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _requests_send(tape: Tape, requests: Any) -> Any:
    def make(original: Any) -> Any:
        def send(self: Any, request: Any, **options: Any) -> Any:
            # A redirect calls send again from inside, so only the outer call counts.
            if tape.mode == OFF or _inside.get() == "requests" or options.get("stream") or self.stream:
                return original(self, request, **options)
            if tape.mode == REPLAY:
                response = tape.next(request.method, request.url)
                for step in (*response.history, response):
                    self.cookies.update(step.cookies)
                return requests.hooks.dispatch_hook("response", request.hooks, response, **options)
            token = _inside.set("requests")
            try:
                response = original(self, request, **options)
            finally:
                _inside.reset(token)
            if tape.mode == LIVE:
                return tape.after_live(response)
            tape.keep(request.method, request.url, response)
            return response
        return send
    return make


def _httpx_send(tape: Tape) -> Any:
    def make(original: Any) -> Any:
        def send(self: Any, request: Any, *, stream: bool = False, **options: Any) -> Any:
            if tape.mode == OFF or stream:
                return original(self, request, stream=stream, **options)
            if tape.mode == REPLAY:
                response = tape.next(request.method, str(request.url))
                self.cookies.extract_cookies(response)
                for hook in self.event_hooks["response"]:
                    hook(response)
                return response
            response = original(self, request, **options)
            if tape.mode == LIVE:
                return tape.after_live(response)
            tape.keep(request.method, str(request.url), response)
            return response
        return send
    return make


def _httpx_async_send(tape: Tape) -> Any:
    def make(original: Any) -> Any:
        async def send(self: Any, request: Any, *, stream: bool = False, **options: Any) -> Any:
            if tape.mode == OFF or stream:
                return await original(self, request, stream=stream, **options)
            if tape.mode == REPLAY:
                response = tape.next(request.method, str(request.url))
                self.cookies.extract_cookies(response)
                for hook in self.event_hooks["response"]:
                    await hook(response)
                return response
            response = await original(self, request, **options)
            if tape.mode == LIVE:
                return tape.after_live(response)
            tape.keep(request.method, str(request.url), response)
            return response
        return send
    return make


def _werkzeug_open(tape: Tape, werkzeug: Any) -> Any:
    def make(original: Any) -> Any:
        def open(self: Any, *args: Any, buffered: bool = False, follow_redirects: bool = False,
                 **options: Any) -> Any:
            if tape.mode == OFF or _inside.get() == "werkzeug":
                return original(self, *args, buffered=buffered, follow_redirects=follow_redirects,
                                **options)
            request = args[0] if args and not isinstance(args[0], str) else None
            if isinstance(request, dict):
                request = werkzeug.EnvironBuilder.from_environ(request).get_request()
            elif isinstance(request, werkzeug.EnvironBuilder):
                request = request.get_request()
            elif request is None:
                request = werkzeug.EnvironBuilder(*args, **options).get_request()
            if tape.mode == REPLAY:
                return tape.next(request.method, request.url)
            token = _inside.set("werkzeug")
            try:
                response = original(self, request, buffered=buffered,
                                    follow_redirects=follow_redirects)
            finally:
                _inside.reset(token)
            if tape.mode == LIVE:
                return tape.after_live(response)
            tape.keep(request.method, request.url, response)
            return response
        return open
    return make


def _django_place(request: dict) -> tuple[str, str]:
    """The method and address in a WSGI environ or an ASGI scope."""
    if "PATH_INFO" in request:
        return request.get("REQUEST_METHOD", "GET"), f"{request['PATH_INFO']}?{request.get('QUERY_STRING', '')}"
    query = request.get("query_string", b"")
    return request["method"], f"{request['path']}?{query.decode() if isinstance(query, bytes) else query}"


def _django_request(tape: Tape) -> Any:
    def make(original: Any) -> Any:
        def request(self: Any, **details: Any) -> Any:
            if tape.mode == OFF:
                return original(self, **details)
            place = _django_place(details)
            if tape.mode == REPLAY:
                response = tape.next(*place)
                self.cookies.update(response.cookies)
                return response
            response = original(self, **details)
            if response.streaming:
                return response
            if tape.mode == LIVE:
                return tape.after_live(response)
            tape.keep(*place, response)
            return response
        return request
    return make


def _django_async_request(tape: Tape) -> Any:
    def make(original: Any) -> Any:
        async def request(self: Any, **details: Any) -> Any:
            if tape.mode == OFF:
                return await original(self, **details)
            place = _django_place(details)
            if tape.mode == REPLAY:
                response = tape.next(*place)
                self.cookies.update(response.cookies)
                return response
            response = await original(self, **details)
            if response.streaming:
                return response
            if tape.mode == LIVE:
                return tape.after_live(response)
            tape.keep(*place, response)
            return response
        return request
    return make
