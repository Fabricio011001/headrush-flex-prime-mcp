"""Address lookup, retries and connection errors, without touching the network."""

import socket

import httpx
import pytest

from headrush_mcp import client as client_module
from headrush_mcp.client import BLOCKS, RIGS, HeadRushClient, HeadRushError, ipv4_address
from headrush_mcp.server import timeout_from_env

AMP = "/Evil/Engine/Patch/Amp"
OK = {"dirty": False, "loadedName": "Mine", "loadedID": "x", "AllRigNames": ["Mine"]}


class Flaky:
    """A pedal that fails its first `failures` requests with `error`, then answers.

    With `on`, only requests with that HTTP method fail or count.
    """

    def __init__(self, error: type[httpx.HTTPError] | None = None, failures: int = 0, on: str | None = None) -> None:
        self.error, self.failures, self.on = error, failures, on
        self.requests: list[httpx.Request] = []
        self.failed = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.error and self.failed < self.failures and self.on in (None, request.method):
            self.failed += 1
            raise self.error("simulated", request=request)
        if "object-meta" in request.url.path:
            return httpx.Response(200, json={"properties": {"Bass": {"type": "number"}}})
        return httpx.Response(200, json=OK if request.method == "GET" else {"methodReturnValue": True})


def make(pedal: Flaky, resolver=None, naps: list | None = None, writes: bool = True) -> HeadRushClient:
    return HeadRushClient(
        host="pedal.local",
        allow_writes=writes,
        transport=httpx.MockTransport(pedal),
        resolver=resolver,
        sleep=(naps if naps is not None else []).append,
    )


# Address lookup


def test_ipv4_address_prefers_the_ipv4_record(monkeypatch: pytest.MonkeyPatch):
    asked = []

    def fake(host, port, family=0, kind=0):
        asked.append(family)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.7", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert ipv4_address("headrushflexprime.local") == "192.0.2.7"
    assert asked == [socket.AF_INET]


@pytest.mark.parametrize("host", ["192.0.2.7", "fe80::1", "pedal.local:8080"])
def test_ipv4_address_leaves_addresses_and_ports_alone(monkeypatch: pytest.MonkeyPatch, host):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("looked up"))
    assert ipv4_address(host) == host


def test_ipv4_address_falls_back_to_the_name(monkeypatch: pytest.MonkeyPatch):
    def missing(*args, **kwargs):
        raise socket.gaierror("no IPv4 record")

    monkeypatch.setattr(socket, "getaddrinfo", missing)
    assert ipv4_address("pedal.local") == "pedal.local"


def test_starting_up_does_no_lookup(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: pytest.fail("looked up at start"))
    HeadRushClient(host="headrushflexprime.local")


def test_requests_go_to_the_resolved_address_looked_up_once():
    pedal, lookups = Flaky(), []

    def resolver(host):
        lookups.append(host)
        return "192.0.2.7"

    client = make(pedal, resolver)
    client.get_properties(RIGS)
    client.get_properties(BLOCKS)
    assert lookups == ["pedal.local"]
    assert {r.url.host for r in pedal.requests} == {"192.0.2.7"}
    assert client.status()["address"] == "192.0.2.7"


def test_an_ipv6_address_is_bracketed():
    pedal = Flaky()
    make(pedal, lambda host: "fe80::1").get_properties(RIGS)
    assert str(pedal.requests[0].url).startswith("http://[fe80::1]/api/v1/")


# Retries


def test_a_refused_connection_is_retried_after_looking_the_name_up_again():
    pedal, naps, addresses = Flaky(httpx.ConnectError, failures=1), [], iter(["192.0.2.7", "192.0.2.8"])
    client = make(pedal, lambda host: next(addresses), naps)
    assert client.get_properties(RIGS) == OK
    assert [r.url.host for r in pedal.requests] == ["192.0.2.7", "192.0.2.8"]
    assert naps == [0.5]


def test_a_write_is_retried_when_it_was_never_sent():
    pedal = Flaky(httpx.ConnectError, failures=2, on="PUT")
    make(pedal).set_properties(AMP, {"Bass": 0.5})
    puts = [r for r in pedal.requests if r.method == "PUT"]
    assert len(puts) == 3


def test_a_pedal_that_stays_unreachable_says_what_to_check(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(client_module, "_resolves", lambda host: True)
    pedal, naps = Flaky(httpx.ConnectError, failures=99), []
    with pytest.raises(HeadRushError, match=r"Couldn't connect to the pedal at pedal.local \(192.0.2.7\).*HeadRush Remote is on"):
        make(pedal, lambda host: "192.0.2.7", naps).get_properties(RIGS)
    assert len(pedal.requests) == 3
    assert naps == [0.5, 1.0]


def test_a_name_that_does_not_resolve_suggests_the_ip(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(client_module, "_resolves", lambda host: False)
    with pytest.raises(HeadRushError, match="Couldn't find 'pedal.local'.*HEADRUSH_HOST"):
        make(Flaky(httpx.ConnectError, failures=99), lambda host: host).get_properties(RIGS)


@pytest.mark.parametrize("error", [httpx.ReadError, httpx.RemoteProtocolError, httpx.WriteError])
def test_a_dropped_read_is_retried(error):
    pedal = Flaky(error, failures=1)
    assert make(pedal).get_properties(RIGS) == OK
    assert len(pedal.requests) == 2


def test_a_dropped_read_method_call_is_retried():
    pedal = Flaky(httpx.ReadError, failures=1)
    assert make(pedal).call(BLOCKS, "blockPresets", ["Amp"]) is True
    assert len(pedal.requests) == 2


@pytest.mark.parametrize(
    ("action", "method"),
    [
        (lambda c: c.set_properties(AMP, {"Bass": 0.5}), "PUT"),
        (lambda c: c.call(RIGS, "saveRig", []), "POST"),
    ],
)
def test_a_dropped_write_is_not_sent_again(action, method):
    pedal = Flaky(httpx.ReadError, failures=1, on=method)
    with pytest.raises(HeadRushError, match="may or may not have been made"):
        action(make(pedal))
    assert len([r for r in pedal.requests if r.method == method]) == 1


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectTimeout])
def test_a_timeout_is_not_retried_and_says_how_to_wait_longer(error):
    pedal = Flaky(error, failures=1)
    with pytest.raises(HeadRushError, match="within 15 seconds.*HEADRUSH_TIMEOUT"):
        make(pedal).get_properties(RIGS)
    assert len(pedal.requests) == 1


def test_a_write_that_timed_out_may_have_been_made():
    pedal = Flaky(httpx.ReadTimeout, failures=1)
    with pytest.raises(HeadRushError, match="may or may not have been made"):
        make(pedal).call(RIGS, "saveRig", [])


def test_retries_can_be_turned_off():
    pedal = Flaky(httpx.ConnectError, failures=1)
    client = HeadRushClient(host="fake", transport=httpx.MockTransport(pedal), retries=0)
    with pytest.raises(HeadRushError, match="Couldn't connect"):
        client.get_properties(RIGS)
    assert len(pedal.requests) == 1


# Settings


@pytest.mark.parametrize(("value", "seconds"), [(None, 15.0), ("", 15.0), ("5", 5.0), ("2.5", 2.5)])
def test_timeout_from_env(value, seconds):
    assert timeout_from_env(value) == seconds


@pytest.mark.parametrize("value", ["0", "-1", "abc", "nan", "1000"])
def test_a_bad_timeout_stops_the_server(value):
    with pytest.raises(ValueError, match="HEADRUSH_TIMEOUT"):
        timeout_from_env(value)
