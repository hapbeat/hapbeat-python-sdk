"""Playback rate of stream sources (contracts sdk-multi-stream.md §5.11, §7
item 13): fractional read position, linear interpolation, rate 1 bit-exact,
loop seam, a change mid-play keeps the position, finite completion and the
re-splice rewind use the read position.

Deterministic: _mix_locked or a hand-driven hub, recording sinks only. No
sockets, no audio, no live haptics."""

from __future__ import annotations

import struct

from hapbeat import stream
from hapbeat.stream import (
    CHUNK_FRAMES,
    SAMPLE_RATE,
    EndpointStreamMode,
    StreamHub,
)

from .test_stream_mix import NullSink, max_step, sine_pcm
from .test_stream_session_v2 import LEASE, V2_EP, modes_of
from .test_wire_1x import DataSink, clock, tick  # noqa: F401 (pytest fixture)

ENDPOINT = stream.StreamEndpoint("192.0.2.10", "player_1/chest")


def hub_with(pcm: bytes, *, loop: bool = False, rate: float = 1.0, channels: int = 2,
             gain: float = 1.0, pan: float = 0.0):
    hub = StreamHub(NullSink(), lambda: [], send_ahead_sec=0.0)
    session = stream._EndpointSession(endpoint=ENDPOINT)
    pb = hub.play_pcm(pcm, channels=channels, gain=gain, pan=pan, loop=loop,
                      playback_rate=rate, target="player_1")
    session.cursors[pb.id] = 0
    return hub, session, pb


def mix_all(hub, session, *, limit_blocks: int = 400) -> list[int]:
    """Mix until no source is left (finite) or ``limit_blocks``; left channel."""
    out: list[int] = []
    for _ in range(limit_blocks):
        if not session.cursors:
            break
        with hub._lock:
            frames = hub._chunk_frames_locked(session)
            if frames <= 0:
                break
            data, finished = hub._mix_locked(session, frames)
            for source_id in finished:
                session.cursors.pop(source_id, None)
        out += struct.unpack(f"<{len(data) // 2}h", data)[0::2]
    return out


def mix_blocks(hub, session, blocks: int) -> list[int]:
    out: list[int] = []
    for _ in range(blocks):
        with hub._lock:
            data, _ = hub._mix_locked(session, CHUNK_FRAMES)
        out += struct.unpack(f"<{len(data) // 2}h", data)[0::2]
    return out


def frequency(samples: list[int]) -> float:
    rising = sum(1 for a, b in zip(samples, samples[1:]) if a < 0 <= b)
    return rising * SAMPLE_RATE / len(samples)


def test_rate_is_clamped_and_defaults_to_one():
    hub, _session, pb = hub_with(sine_pcm(100, 0.1))
    assert pb.playback_rate == 1.0
    pb.playback_rate = 10
    assert pb.playback_rate == 4.0 and hub._sources[pb.id].rate == 4.0
    pb.playback_rate = 0
    assert pb.playback_rate == 0.25 and hub._sources[pb.id].rate == 0.25
    pb.playback_rate = float("nan")
    assert pb.playback_rate == 1.0
    _hub, _s, pb2 = hub_with(sine_pcm(100, 0.1), rate=-3)
    assert pb2.playback_rate == 0.25


def test_rate_one_is_a_bit_exact_copy():
    # every sample value, finite: the output is the source x gain, unchanged
    values = [((i * 7919) % 65536) - 32768 for i in range(3000)]
    pcm = struct.pack(f"<{len(values)}h", *values)
    for rate in (None, 1.0):
        hub = StreamHub(NullSink(), lambda: [], send_ahead_sec=0.0)
        session = stream._EndpointSession(endpoint=ENDPOINT)
        kwargs = {} if rate is None else {"playback_rate": rate}
        pb = hub.play_pcm(pcm, channels=1, target="player_1", **kwargs)
        session.cursors[pb.id] = 0
        assert mix_all(hub, session) == values
        # the read position stays on whole frames
        assert not session.cursors


def test_rate_returning_to_one_on_a_whole_frame_is_bit_exact_again():
    ramp = struct.pack("<4096h", *range(4096))
    hub, session, pb = hub_with(ramp, loop=True, rate=2.0, channels=1)
    mix_blocks(hub, session, 1)                  # 256 frames at rate 2 -> 512
    assert session.cursors[pb.id] == 512
    pb.playback_rate = 1.0
    out = mix_blocks(hub, session, 1)
    assert out == list(range(512, 512 + CHUNK_FRAMES))


def test_rate_two_doubles_frequency_and_halves_length():
    pcm = sine_pcm(100, 1.0)                     # 16000 frames
    for rate, freq, length in ((2.0, 200, 8000), (0.5, 50, 32000), (1.0, 100, 16000)):
        hub, session, _pb = hub_with(pcm, rate=rate)
        out = mix_all(hub, session)
        assert len(out) == length, (rate, len(out))
        assert abs(frequency(out) - freq) <= 2, (rate, frequency(out))


def test_finite_source_holds_its_last_frame_instead_of_interpolating_past_it():
    pcm = struct.pack("<2h", 0, 1000)            # 2 mono frames
    hub, session, _pb = hub_with(pcm, rate=0.5, channels=1)
    assert mix_all(hub, session) == [0, 500, 1000, 1000]


def test_loop_interpolates_its_last_frame_into_its_first():
    pcm = struct.pack("<4h", 0, 1000, 2000, 3000)
    hub, session, _pb = hub_with(pcm, loop=True, rate=0.5, channels=1)
    out = mix_blocks(hub, session, 1)[:10]
    # ... 3000 at frame 3, 1500 halfway between frame 3 and frame 0, then 0
    assert out == [0, 500, 1000, 1500, 2000, 2500, 3000, 1500, 0, 500]


def test_change_mid_play_keeps_the_read_position_continuous():
    pcm = sine_pcm(100, 0.5)
    hub, session, pb = hub_with(pcm, loop=True, rate=1.0)
    before = mix_blocks(hub, session, 4)
    position = session.cursors[pb.id]
    pb.playback_rate = 2.0
    assert session.cursors[pb.id] == position    # no jump on the change
    after = mix_blocks(hub, session, 4)
    pb.playback_rate = 0.5
    later = mix_blocks(hub, session, 4)
    steady_1 = max_step(before)
    steady_2 = max_step(after[CHUNK_FRAMES:])
    joined = before + after + later
    # the block boundaries add no larger step than the faster steady state
    assert max_step(joined) <= max(steady_1, steady_2) + 2


def test_resplice_rewinds_by_what_each_block_advanced(clock):  # noqa: F811
    ramp = struct.pack("<16000h", *range(16000))
    sink = DataSink()
    hub = StreamHub(sink, lambda: [V2_EP], send_ahead_sec=0.5,
                    mode_provider=modes_of({V2_EP: EndpointStreamMode(LEASE)}))
    hub.play_pcm(ramp, loop=True, playback_rate=2.0)
    tick(hub)
    clock.t += 0.1
    tick(hub)
    mark = len(sink.events)
    hub.play_pcm(struct.pack("<h", 10000) * 1600)        # 100 ms one-shot
    assert [e[0] for e in sink.events[mark:mark + 2]] == ["end", "begin"]
    tick(hub)
    data = [e for e in sink.events[mark:] if e[0] == "data"]
    first = struct.unpack_from("<2h", data[0][4])
    # 0.1 s = 1600 output frames at rate 2 = source frame 3200
    assert first == (3200 + 10000, 3200 + 10000)
    hub.close()


def test_resplice_after_a_rate_change_uses_the_block_rates(clock):  # noqa: F811
    ramp = struct.pack("<16000h", *range(16000))
    sink = DataSink()
    hub = StreamHub(sink, lambda: [V2_EP], send_ahead_sec=0.5,
                    mode_provider=modes_of({V2_EP: EndpointStreamMode(LEASE)}))
    pb = hub.play_pcm(ramp, loop=True)
    tick(hub)                       # ~0.5 s sent ahead at rate 1
    pb.playback_rate = 2.0
    clock.t += 0.1
    tick(hub)                       # the next blocks at rate 2
    session = hub._sessions[V2_EP]
    rates = {starts[pb.id][1] for _s, _f, starts in session.history}
    assert rates == {1.0, 2.0}
    mark = len(sink.events)
    hub.play_pcm(struct.pack("<h", 10000) * 1600)
    tick(hub)
    data = [e for e in sink.events[mark:] if e[0] == "data"]
    first = struct.unpack_from("<2h", data[0][4])
    # output frame 1600 was read at rate 1 (block count x rate would be wrong)
    assert first == (1600 + 10000, 1600 + 10000)
    hub.close()


def test_hapbeat_stream_pcm_takes_playback_rate():
    from .test_stream_session_v2 import make_hb
    hb = make_hb()
    try:
        pb = hb.stream_pcm(struct.pack("<h", 1000) * 160, playback_rate=3.0)
        assert pb.playback_rate == 3.0
        assert hb._stream_hub._sources[pb.id].rate == 3.0
    finally:
        hb.close()


def test_limiter_untouched_and_mono_sources_resample_both_channels():
    pcm = struct.pack("<2h", 0, 1000)
    hub, session, _pb = hub_with(pcm, rate=0.5, channels=1, pan=-1.0)
    with hub._lock:
        data, _ = hub._mix_locked(session, 4)
    samples = struct.unpack("<8h", data)
    assert samples[0::2] == (0, 500, 1000, 1000)
    assert samples[1::2] == (0, 0, 0, 0)
