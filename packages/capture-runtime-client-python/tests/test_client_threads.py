"""One client shared by several threads: contract discovery runs once and holds up nothing else."""

from __future__ import annotations

import inspect
import sys
import threading
from collections.abc import Callable
from types import FrameType
from typing import Any

import httpx
import pytest
from test_client_sdk import _discovery_routes

from capture_runtime_client import (
    CaptureProtocolError,
    CaptureRuntimeClient,
    CaptureTransportError,
    InMemoryRuntimeTransport,
)
from capture_runtime_client._discovery import SharedDiscovery

READY = "/v2/health/ready"
INDEX = "/meta/v2/contracts"
INSTALLATIONS = "/v2/runtime/installations"
# Only a defect reaches this limit; no test waits for time to pass.
LIMIT_SECONDS = 10


class HeldTransport(InMemoryRuntimeTransport):
    """Hold every request for ``held_path`` until ``release``; then run ``on_release``."""

    def __init__(self, held_path: str) -> None:
        super().__init__(
            {
                **_discovery_routes(),
                ("GET", INSTALLATIONS): lambda request: httpx.Response(
                    200, json={"items": []}, request=request
                ),
            }
        )
        self.held_path = held_path
        self.release = threading.Event()
        self.on_release: Callable[[], None] = lambda: None
        self.paths: list[str] = []

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        self.paths.append(path)
        if path == self.held_path:
            assert self.release.wait(LIMIT_SECONDS)
            self.on_release()
        return super().request(method, path, **kwargs)

    def close(self) -> None:
        self.on_release = _fail("closed")
        self.release.set()


class Call(threading.Thread):
    """Run one client call in its own thread and keep its result or error."""

    def __init__(self, action: Callable[[], object]) -> None:
        super().__init__(daemon=True)
        self._action = action
        self.waiting_or_finished = threading.Event()
        self.result: object = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.result = self._action()
        except BaseException as error:
            self.error = error
        finally:
            self.waiting_or_finished.set()

    def start_until_waiting(self) -> Call:
        self.start()
        assert self.waiting_or_finished.wait(LIMIT_SECONDS)
        return self

    def finish(self) -> Call:
        self.join(LIMIT_SECONDS)
        assert not self.is_alive()
        return self


@pytest.fixture(autouse=True)
def _report_waiting_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a ``Call`` say that it is about to wait, so that no test has to sleep."""
    wait = threading.Event.wait

    def reporting_wait(event: threading.Event, timeout: float | None = None) -> bool:
        caller = threading.current_thread()
        if isinstance(caller, Call):
            caller.waiting_or_finished.set()
        return wait(event, timeout)

    monkeypatch.setattr(threading.Event, "wait", reporting_wait)


def _fail(message: str) -> Callable[[], None]:
    def fail() -> None:
        raise CaptureTransportError(message)

    return fail


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("list_installations", "discover"),
        ("discover", "list_installations"),
        ("list_installations", "list_installations"),
    ],
)
def test_two_calls_at_the_same_time_share_one_discovery(first: str, second: str) -> None:
    transport = HeldTransport(INDEX)
    client = CaptureRuntimeClient(transport=transport)
    calls = [Call(getattr(client, name)).start_until_waiting() for name in (first, second)]

    # The second call sends nothing while the first one is still checking the contract.
    assert transport.paths == [READY, INDEX]
    transport.release.set()

    assert [call.finish().error for call in calls] == [None, None]
    expected = {"discover": client.discover(), "list_installations": []}
    assert [call.result for call in calls] == [expected[first], expected[second]]
    assert transport.paths.count(INDEX) == 1


def test_many_threads_run_one_discovery() -> None:
    transport = HeldTransport(INDEX)
    client = CaptureRuntimeClient(transport=transport)
    together = threading.Barrier(16)

    def discover() -> object:
        together.wait(LIMIT_SECONDS)
        return client.discover()

    calls = [Call(discover) for _ in range(together.parties)]
    for call in calls:
        call.start()
    for call in calls:
        assert call.waiting_or_finished.wait(LIMIT_SECONDS)
    transport.release.set()

    assert [call.finish().error for call in calls] == [None] * len(calls)
    assert all(call.result is client.discover() for call in calls)
    assert transport.paths.count(INDEX) == 1


def test_a_call_that_joins_just_as_the_discovery_ends_gets_its_result() -> None:
    transport = HeldTransport(INDEX)
    client = CaptureRuntimeClient(transport=transport)
    first = Call(client.discover).start_until_waiting()
    source, start = inspect.getsourcelines(SharedDiscovery._join_or_start)
    last_line = start + len(source) - 1

    def let_the_first_call_end(frame: FrameType, event: str, _arg: object) -> Any:
        if frame.f_code is not SharedDiscovery._join_or_start.__code__:
            return None
        if event == "line" and frame.f_lineno == last_line:
            transport.release.set()
            # The first call cannot end while this one joins: the wait then runs out.
            first.join(0.2)
        return let_the_first_call_end

    def discover_while_the_first_call_ends() -> object:
        sys.settrace(let_the_first_call_end)
        try:
            return client.discover()
        finally:
            sys.settrace(None)

    second = Call(discover_while_the_first_call_ends)
    second.start()

    assert second.finish().error is None
    assert first.finish().error is None
    assert second.result is first.result
    assert transport.paths.count(INDEX) == 1


def test_a_failed_discovery_fails_every_waiting_call_and_the_next_call_tries_again() -> None:
    transport = HeldTransport(INDEX)
    transport.on_release = _fail("runtime is starting")
    client = CaptureRuntimeClient(transport=transport, max_retries=0)
    actions = (client.discover, client.list_installations, client.discover)
    calls = [Call(action).start_until_waiting() for action in actions]
    transport.release.set()

    for call in calls:
        assert isinstance(call.finish().error, CaptureTransportError)
        assert "runtime is starting" in str(call.error)
    # The waiting calls did not each repeat the failed discovery, nor go on without it.
    assert transport.paths == [READY, INDEX]

    transport.on_release = lambda: None
    assert client.list_installations() == []
    assert transport.paths.count(INDEX) == 2


def test_a_waiting_call_takes_over_an_interrupted_discovery() -> None:
    transport = HeldTransport(INDEX)
    client = CaptureRuntimeClient(transport=transport)

    def interrupt_once() -> None:
        transport.on_release = lambda: None
        raise KeyboardInterrupt

    transport.on_release = interrupt_once
    interrupted, waiting = (
        Call(action).start_until_waiting()
        for action in (client.discover, client.list_installations)
    )
    transport.release.set()

    assert isinstance(interrupted.finish().error, KeyboardInterrupt)
    assert waiting.finish().error is None
    assert transport.paths.count(INDEX) == 2


@pytest.mark.parametrize("name", ["discover", "list_installations"])
def test_a_call_from_inside_the_discovery_is_reported_as_re_entered(name: str) -> None:
    transport = HeldTransport(INDEX)
    transport.release.set()
    client = CaptureRuntimeClient(transport=transport)
    transport.on_release = getattr(client, name)

    with pytest.raises(CaptureProtocolError, match="re-entered"):
        client.discover()
    assert INSTALLATIONS not in transport.paths

    transport.on_release = lambda: None
    assert client.list_installations() == []


def test_readiness_answers_during_a_discovery() -> None:
    transport = HeldTransport(INDEX)
    client = CaptureRuntimeClient(transport=transport)
    discovering = Call(client.discover).start_until_waiting()

    assert Call(client.handshake).start_until_waiting().finish().error is None
    assert discovering.is_alive()

    transport.release.set()
    assert discovering.finish().error is None


def test_a_slow_request_holds_up_no_other_call() -> None:
    transport = HeldTransport(INSTALLATIONS)
    client = CaptureRuntimeClient(transport=transport)
    slow = Call(client.list_installations).start_until_waiting()

    assert Call(client.discover).start_until_waiting().finish().error is None
    assert slow.is_alive()

    transport.release.set()
    assert slow.finish().error is None


def test_close_during_a_discovery_ends_every_waiting_call() -> None:
    transport = HeldTransport(INDEX)
    client = CaptureRuntimeClient(transport=transport, max_retries=0)
    calls = [
        Call(action).start_until_waiting()
        for action in (client.discover, client.list_installations)
    ]

    assert Call(client.close).start_until_waiting().finish().error is None

    for call in calls:
        assert isinstance(call.finish().error, CaptureTransportError)
        assert "closed" in str(call.error)
