"""Unit tests for PlaybackReporter: what gets reported to Plex, when, and at what position."""
import threading

import pytest

from skill import timeline
from skill.timeline import PlaybackReporter, client_identity, ORPHAN_GRACE_MS

DEVICE = 'amzn1.ask.device.kitchen'
OTHER_DEVICE = 'amzn1.ask.device.office'
TRACK = {'rating_key': '201', 'title': 'Higher', 'duration': 200_000}
OTHER_TRACK = {'rating_key': '202', 'title': 'My Sacrifice', 'duration': 300_000}


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture
def sent():
    return []


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def reporter(sent, clock):
    def send(**kwargs):
        sent.append(kwargs)
        return True
    return PlaybackReporter(send=send, clock=clock, interval=10, enabled=True, heartbeat=False)


def _summary(sent):
    return [(s['rating_key'], s['state'], s['time_ms']) for s in sent]


# ── Identity ────────────────────────────────────────────────────────────────

def test_client_identity_is_stable_per_device_and_hides_the_raw_device_id():
    client_id, name = client_identity(DEVICE)
    assert client_identity(DEVICE) == (client_id, name)
    assert client_identity(OTHER_DEVICE)[0] != client_id
    assert DEVICE not in client_id and DEVICE not in name
    assert client_id.startswith('echo-plexodus-')
    assert name.startswith('Alexa (')


# ── Events ──────────────────────────────────────────────────────────────────

def test_playing_reports_offset_duration_and_device_identity(reporter, sent):
    reporter.playing(DEVICE, TRACK, 5000)

    assert _summary(sent) == [('201', 'playing', 5000)]
    client_id, name = client_identity(DEVICE)
    assert sent[0]['client_id'] == client_id
    assert sent[0]['device_name'] == name
    assert sent[0]['duration_ms'] == 200_000


def test_heartbeat_reports_estimated_position_while_playing(reporter, sent, clock):
    reporter.playing(DEVICE, TRACK, 5000)
    clock.advance(10)
    reporter.tick()
    clock.advance(10)
    reporter.tick()

    assert _summary(sent)[1:] == [('201', 'playing', 15_000), ('201', 'playing', 25_000)]


def test_heartbeat_position_never_exceeds_track_duration(reporter, sent, clock):
    reporter.playing(DEVICE, TRACK, 195_000)
    clock.advance(10)
    reporter.tick()
    assert sent[-1]['time_ms'] == 200_000
    assert sent[-1]['state'] == 'playing'


def test_paused_reports_once_and_stops_heartbeats(reporter, sent, clock):
    reporter.playing(DEVICE, TRACK, 0)
    clock.advance(30)
    reporter.paused(DEVICE, TRACK, 30_000)
    clock.advance(60)
    reporter.tick()

    assert _summary(sent) == [('201', 'playing', 0), ('201', 'paused', 30_000)]


def test_resuming_after_pause_restarts_heartbeats_from_the_new_offset(reporter, sent, clock):
    reporter.playing(DEVICE, TRACK, 0)
    reporter.paused(DEVICE, TRACK, 30_000)
    clock.advance(600)
    reporter.playing(DEVICE, TRACK, 30_000)
    clock.advance(10)
    reporter.tick()

    # Same track resumed: no "stopped" in between.
    assert _summary(sent) == [
        ('201', 'playing', 0), ('201', 'paused', 30_000),
        ('201', 'playing', 30_000), ('201', 'playing', 40_000),
    ]


def test_paused_for_a_track_never_reported_playing_is_ignored(reporter, sent):
    reporter.paused(DEVICE, TRACK, 1000)
    reporter.playing(DEVICE, TRACK, 0)
    reporter.paused(DEVICE, OTHER_TRACK, 1000)
    assert _summary(sent) == [('201', 'playing', 0)]


def test_a_new_track_on_the_same_device_stops_the_previous_one_first(reporter, sent, clock):
    reporter.playing(DEVICE, TRACK, 0)
    clock.advance(42)
    reporter.playing(DEVICE, OTHER_TRACK, 0)

    assert _summary(sent) == [
        ('201', 'playing', 0), ('201', 'stopped', 42_000), ('202', 'playing', 0),
    ]
    clock.advance(10)
    sent.clear()
    reporter.tick()
    assert _summary(sent) == [('202', 'playing', 10_000)]


def test_stopped_reports_and_ends_the_session(reporter, sent, clock):
    reporter.playing(DEVICE, TRACK, 0)
    reporter.stopped(DEVICE, TRACK, 200_000)
    clock.advance(10)
    reporter.tick()

    assert _summary(sent) == [('201', 'playing', 0), ('201', 'stopped', 200_000)]
    assert reporter.sessions() == {}


def test_stopped_without_a_known_session_still_reports(reporter, sent):
    # e.g. the container restarted mid-track and Alexa then says it finished.
    reporter.stopped(DEVICE, TRACK, 200_000)
    assert _summary(sent) == [('201', 'stopped', 200_000)]
    assert sent[0]['client_id'] == client_identity(DEVICE)[0]


def test_stop_device_ends_whatever_is_open(reporter, sent, clock):
    reporter.playing(DEVICE, TRACK, 0)
    clock.advance(20)
    reporter.stop_device(DEVICE)
    reporter.stop_device(DEVICE)  # nothing left: no second report

    assert _summary(sent) == [('201', 'playing', 0), ('201', 'stopped', 20_000)]


def test_devices_are_tracked_independently(reporter, sent, clock):
    reporter.playing(DEVICE, TRACK, 0)
    reporter.playing(OTHER_DEVICE, OTHER_TRACK, 0)
    reporter.paused(DEVICE, TRACK, 5000)
    clock.advance(10)
    sent.clear()
    reporter.tick()

    assert _summary(sent) == [('202', 'playing', 10_000)]
    assert sent[0]['client_id'] == client_identity(OTHER_DEVICE)[0]


def test_heartbeat_closes_a_session_whose_finish_event_never_arrived(reporter, sent, clock):
    reporter.playing(DEVICE, TRACK, 0)
    clock.advance((200_000 + ORPHAN_GRACE_MS) / 1000 + 1)
    reporter.tick()

    assert _summary(sent)[-1] == ('201', 'stopped', 200_000)
    assert reporter.sessions() == {}
    sent.clear()
    reporter.tick()
    assert sent == []


def test_heartbeat_keeps_reporting_shortly_past_the_end_within_grace(reporter, sent, clock):
    # Alexa's finish event can lag the estimate a little; don't close early.
    reporter.playing(DEVICE, TRACK, 0)
    clock.advance(205)
    reporter.tick()
    assert _summary(sent)[-1] == ('201', 'playing', 200_000)
    assert DEVICE in reporter.sessions()


def test_disabled_reporter_sends_nothing(sent, clock):
    r = PlaybackReporter(send=lambda **kw: sent.append(kw), clock=clock, enabled=False, heartbeat=False)
    r.playing(DEVICE, TRACK, 0)
    r.paused(DEVICE, TRACK, 0)
    r.stopped(DEVICE, TRACK, 0)
    r.stop_device(DEVICE)
    r.tick()
    assert sent == []


def test_tracks_without_a_rating_key_are_ignored(reporter, sent):
    reporter.playing(DEVICE, {'title': 'mystery', 'duration': 1000}, 0)
    reporter.playing(DEVICE, None, 0)
    assert sent == []


def test_a_failing_send_never_raises_into_the_caller(clock):
    def boom(**kwargs):
        raise RuntimeError('plex exploded')
    r = PlaybackReporter(send=boom, clock=clock, heartbeat=False)
    r.playing(DEVICE, TRACK, 0)  # must not raise
    r.tick()
    r.stopped(DEVICE, TRACK, 0)


def test_default_send_is_the_plex_client_resolved_at_call_time(monkeypatch, clock):
    calls = []
    monkeypatch.setattr(timeline.plex_client, 'report_timeline', lambda **kw: calls.append(kw))
    r = PlaybackReporter(clock=clock, heartbeat=False)
    r.playing(DEVICE, TRACK, 0)
    assert calls and calls[0]['state'] == 'playing'
    assert calls[0]['version'] == timeline.APP_VERSION


# ── Heartbeat thread ────────────────────────────────────────────────────────

def test_heartbeat_thread_starts_on_play_and_ticks_until_shutdown():
    ticked = threading.Event()
    sent = []

    def send(**kwargs):
        sent.append(kwargs)
        if len(sent) >= 3:
            ticked.set()

    r = PlaybackReporter(send=send, interval=0.01, heartbeat=True)
    try:
        r.playing(DEVICE, TRACK, 0)
        r.playing(DEVICE, TRACK, 0)  # a second play doesn't start a second thread
        assert ticked.wait(timeout=5), 'heartbeat never re-reported the playing session'
        assert sum(t.name == 'plex-timeline' for t in threading.enumerate()) == 1
    finally:
        r.shutdown()
    assert not r._thread.is_alive()
