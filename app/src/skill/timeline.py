"""
Reports Alexa playback to Plex as player timeline updates.

Plex only lists a stream under "Now Playing", and only counts a play toward
history, when a player keeps reporting what it is playing and where. Alexa tells
the skill when playback starts, stops and finishes, but sends nothing in between,
and Plex drops a session that goes quiet. So while a device is playing, a
background heartbeat keeps reporting it, estimating the position from the
offset Alexa last gave plus the time since then.
"""
import hashlib
import logging
import os
import threading
import time

from _version import __version__ as _CODE_VERSION
from plex import client as plex_client

logger = logging.getLogger(__name__)

REPORT_ENABLED = os.environ.get('PLEX_REPORT_PLAYBACK', 'true').lower() not in ('0', 'false', 'no')
HEARTBEAT_INTERVAL_SECONDS = max(1, int(os.environ.get('PLEX_TIMELINE_INTERVAL_SECONDS', 10)))
APP_VERSION = os.environ.get('APP_VERSION') or _CODE_VERSION

# If the estimated position runs this far past the end of a track and Alexa still
# hasn't said it finished (or stopped), assume the event was lost and close the
# session, so a stalled stream can't show as "playing" forever.
ORPHAN_GRACE_MS = 60_000


def client_identity(device_id):
    """
    A stable Plex client identifier and display name for one Echo device. The
    Alexa device ID is hashed so it never leaves this container.
    """
    digest = hashlib.sha256((device_id or 'unknown').encode()).hexdigest()
    return f'echo-plexodus-{digest[:16]}', f'Alexa ({digest[:6]})'


class PlaybackReporter:
    """
    Tracks what each Echo is playing and reports it to Plex. One lock covers both
    the state change and the network call, so reports for a device always reach
    Plex in the order they happened (a heartbeat's "playing" can never land after
    a "stopped").
    """

    def __init__(self, send=None, clock=time.monotonic, interval=HEARTBEAT_INTERVAL_SECONDS,
                 enabled=REPORT_ENABLED, heartbeat=True):
        self._send = send
        self._clock = clock
        self.interval = interval
        self.enabled = enabled
        self.heartbeat = heartbeat
        self._sessions = {}  # device_id -> session dict
        self._lock = threading.RLock()
        self._thread = None
        self._stop = threading.Event()

    # ── Events from Alexa ─────────────────────────────────────────────────────

    def playing(self, device_id, track, offset_ms):
        if not self._usable(track):
            return
        with self._lock:
            previous = self._sessions.get(device_id)
            if previous and str(previous['track']['rating_key']) != str(track['rating_key']):
                # A different track took over on this Echo: end the old one first.
                self._report(previous, 'stopped', self._position(previous))
            client_id, device_name = client_identity(device_id)
            session = {
                'track': track,
                'client_id': client_id,
                'device_name': device_name,
                'state': 'playing',
                'offset_ms': int(offset_ms or 0),
                'since': self._clock(),
            }
            self._sessions[device_id] = session
            self._report(session, 'playing', session['offset_ms'])
        self._ensure_heartbeat()

    def paused(self, device_id, track, offset_ms):
        if not self._usable(track):
            return
        with self._lock:
            session = self._sessions.get(device_id)
            if not session or str(session['track']['rating_key']) != str(track['rating_key']):
                return  # nothing we reported as playing; nothing for Plex to pause
            session['state'] = 'paused'
            session['offset_ms'] = int(offset_ms or 0)
            session['since'] = self._clock()
            self._report(session, 'paused', session['offset_ms'])

    def stopped(self, device_id, track, offset_ms):
        if not self._usable(track):
            return
        with self._lock:
            session = self._sessions.get(device_id)
            if session and str(session['track']['rating_key']) == str(track['rating_key']):
                del self._sessions[device_id]
            else:
                client_id, device_name = client_identity(device_id)
                session = {'track': track, 'client_id': client_id, 'device_name': device_name}
            self._report(session, 'stopped', offset_ms)

    def stop_device(self, device_id):
        """End whatever this Echo has open (e.g. on "Alexa, cancel")."""
        if not self.enabled:
            return
        with self._lock:
            session = self._sessions.pop(device_id, None)
            if session:
                self._report(session, 'stopped', self._position(session))

    # ── Heartbeat ─────────────────────────────────────────────────────────────

    def tick(self):
        """Re-report every playing session. Called by the heartbeat thread."""
        with self._lock:
            for device_id, session in list(self._sessions.items()):
                if session['state'] != 'playing':
                    continue
                duration = int(session['track'].get('duration') or 0)
                position = self._position(session, cap=False)
                if duration and position > duration + ORPHAN_GRACE_MS:
                    logger.info(
                        f"Timeline: no finish event for {session['track'].get('title')!r} on "
                        f"{session['device_name']}; closing its Plex session"
                    )
                    del self._sessions[device_id]
                    self._report(session, 'stopped', duration)
                    continue
                self._report(session, 'playing', self._position(session))

    def reset(self):
        with self._lock:
            self._sessions.clear()

    def sessions(self):
        with self._lock:
            return {k: dict(v) for k, v in self._sessions.items()}

    # ── Internals ─────────────────────────────────────────────────────────────

    def _usable(self, track):
        return self.enabled and track is not None and track.get('rating_key') is not None

    def _position(self, session, cap=True):
        position = session.get('offset_ms', 0)
        if session.get('state') == 'playing':
            position += int((self._clock() - session['since']) * 1000)
        duration = int(session['track'].get('duration') or 0)
        if cap and duration:
            position = min(position, duration)
        return position

    def _report(self, session, state, time_ms):
        track = session['track']
        send = self._send or plex_client.report_timeline
        try:
            send(
                rating_key=track['rating_key'],
                state=state,
                time_ms=time_ms,
                duration_ms=track.get('duration') or 0,
                client_id=session['client_id'],
                device_name=session['device_name'],
                version=APP_VERSION,
            )
        except Exception as e:  # never let reporting break a skill response
            logger.warning(f"Timeline report raised: {e}")

    def _ensure_heartbeat(self):
        if not self.heartbeat:
            return
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name='plex-timeline', daemon=True)
            self._thread.start()

    def shutdown(self):
        """Stop the heartbeat thread (it restarts on the next playing event)."""
        self._stop.set()
        thread = self._thread
        if thread:
            thread.join(timeout=5)

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception as e:
                logger.error(f"Timeline heartbeat error: {e}", exc_info=True)


reporter = PlaybackReporter()
