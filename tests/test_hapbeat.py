"""Lifecycle tests for the high-level Hapbeat client (no real sockets).

Regression focus: ``with hapbeat.connect(...) as hb:`` calls open() twice
(connect() opens, __enter__ opens again). open() must be idempotent so the
double call does not register a duplicate pong listener or leak a second
keepalive thread whose orphaned stop Event keeps it alive after close().
"""

from __future__ import annotations

import threading

import pytest

from hapbeat import hapbeat as hapbeat_mod


class FakeUdpClient:
    """Stands in for UdpClient: records listeners/sends, no sockets."""

    def __init__(self, port=7700, broadcast_addr="255.255.255.255", bind_port=0):
        self.port = port
        self.bind_port = bind_port  # matches UdpClient: default 0 = ephemeral
        self.broadcast_addr = broadcast_addr
        self.listeners = []
        self.open_calls = 0
        self.sent = []
        # Packets that took the discovery fan-out. Kept apart from `sent` so a
        # test can prove PLAY/STOP never take it — duplicating those would fire
        # the haptic twice on firmware without sequence de-duplication.
        self.discovery_sent = []

    def open(self):
        self.open_calls += 1

    def close(self):
        pass

    def add_pong_listener(self, cb):
        self.listeners.append(cb)

    def remove_pong_listener(self, cb):
        try:
            self.listeners.remove(cb)
        except ValueError:
            pass

    def send(self, packet, addr=None):
        # (packet, addr) — addr None means broadcast, so routing tests can
        # assert *where* a packet went, not just that one went out.
        self.sent.append((packet, addr))
        return True

    def send_discovery(self, packet):
        self.discovery_sent.append(packet)
        return True

    def send_many(self, packet, addrs):
        sent = False
        for addr in addrs:
            sent = self.send(packet, addr) or sent
        return sent


def keepalive_threads():
    return [
        t for t in threading.enumerate()
        if t.name == "hapbeat-keepalive" and t.is_alive()
    ]


@pytest.fixture
def fake_client(monkeypatch):
    monkeypatch.setattr(hapbeat_mod, "UdpClient", FakeUdpClient)


def test_open_twice_is_idempotent(fake_client):
    base = len(keepalive_threads())
    hb = hapbeat_mod.Hapbeat(app_name="Test")
    hb.open()
    first_thread = hb._keepalive_thread
    hb.open()
    assert len(hb._client.listeners) == 1
    assert hb._keepalive_thread is first_thread
    assert len(keepalive_threads()) == base + 1
    hb.close()
    assert len(keepalive_threads()) == base


def test_connect_as_context_manager_single_open(fake_client):
    base = len(keepalive_threads())
    with hapbeat_mod.connect(app_name="Test") as hb:
        assert len(hb._client.listeners) == 1
        assert len(keepalive_threads()) == base + 1
        thread = hb._keepalive_thread
    assert not thread.is_alive()  # joined, not orphaned
    assert hb._keepalive_thread is None
    assert hb._client.listeners == []
    assert len(keepalive_threads()) == base


def test_close_is_idempotent_and_reopen_works(fake_client):
    hb = hapbeat_mod.Hapbeat(app_name="Test")
    hb.close()  # never opened: no-op, no connect_status sent
    assert hb._client.sent == []
    hb.open()
    hb.close()
    hb.close()
    hb.open()
    assert len(hb._client.listeners) == 1
    hb.close()
    assert hb._client.listeners == []


def test_play_pan_reaches_the_wire(fake_client):
    """The pan argument must survive the client, not stop at the API."""
    import struct

    from hapbeat import protocol

    hb = hapbeat_mod.Hapbeat(keepalive=False).open()
    try:
        hb.play("kit.evt", 1.0, pan=0.5)
        packet, _addr = hb._client.sent[-1]
        cmd, _seq, payload = protocol.parse_packet(packet)
        assert cmd == protocol.CMD_PLAY
        (pan,) = struct.unpack("<f", payload[-4:])
        assert abs(pan - 0.5) < 1e-6
    finally:
        hb.close()

def test_gain_has_no_upper_cap_and_is_the_same_for_play_and_stream(fake_client):
    """PLAY and a stream carry the same gain: >= 0 as is, NaN / inf / < 0 as 0."""
    import math
    import struct

    from hapbeat import protocol
    from hapbeat.stream import send_gain

    assert send_gain(1.5) == 1.5
    assert send_gain(0.5) == 0.5
    assert send_gain(-0.2) == 0.0
    assert send_gain(math.nan) == 0.0
    assert send_gain(math.inf) == 0.0

    hb = hapbeat_mod.Hapbeat(keepalive=False).open()
    try:
        hb.play("kit.evt", 1.5)
        packet, _addr = hb._client.sent[-1]
        cmd, _seq, payload = protocol.parse_packet(packet)
        assert cmd == protocol.CMD_PLAY
        (gain, _pan) = struct.unpack("<ff", payload[-8:])
        assert gain == 1.5

        pb = hb.stream_pcm(b"\x00\x00" * 16, gain=2.0)
        assert pb.gain == 2.0
        pb.gain = 3.0
        assert pb.gain == 3.0
        pb.gain = -1.0
        assert pb.gain == 0.0
        pb.stop()
    finally:
        hb.close()
