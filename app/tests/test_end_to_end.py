"""
Full-workflow integration test: fakes the Alexa side (hand-built request envelopes
posted to /skill, exactly like Alexa Cloud would) and the Plex side (requests_mock),
and proves the whole loop works — including that the real Plex token never appears
anywhere in what Alexa sees.
"""
import json
import re
import xml.etree.ElementTree as ET

from plex import client as plex_client
from skill import queue as skill_queue

from alexa_envelopes import (
    USER_ID, play_music_envelope, play_playlist_envelope, shuffle_playlist_envelope,
    audio_player_envelope,
)


def _plex_url(path):
    return plex_client.PLEX_URL.rstrip('/') + path


def _search_result(rating_key, title, type_):
    return {'MediaContainer': {'SearchResult': [{'Metadata': {'ratingKey': rating_key, 'title': title, 'type': type_}}]}}


def _track_metadata(rating_key, title, artist, part_key, thumb):
    return {
        'ratingKey': rating_key,
        'title': title,
        'grandparentTitle': artist,
        'parentTitle': 'Human Clay',
        'type': 'track',
        'duration': 210000,
        'thumb': thumb,
        'Media': [{'Part': [{'key': part_key}]}],
    }


def _stub_plex_artist_and_tracks(requests_mock):
    requests_mock.get(_plex_url('/library/search'), json=_search_result('100', 'Creed', 'artist'))
    requests_mock.get(_plex_url('/library/metadata/100/allLeaves'), json={
        'MediaContainer': {
            'Metadata': [
                _track_metadata('201', 'Higher', 'Creed', '/library/parts/2/1/higher.mp3', '/library/metadata/201/thumb/1'),
                _track_metadata('202', 'My Sacrifice', 'Creed', '/library/parts/2/2/sacrifice.mp3', '/library/metadata/202/thumb/1'),
            ]
        }
    })


def _extract_play_directive(response_json):
    directives = response_json['response']['directives']
    play = next(d for d in directives if d['type'] == 'AudioPlayer.Play')
    return play['audioItem']['stream']


def _path_from_public_url(url):
    # https://<hostname>/stream/<token> -> /stream/<token>, so the Flask test client can hit it.
    return '/' + url.split('/', 3)[3]


def test_skill_endpoint_logs_raw_request_at_debug_only(flask_client, requests_mock, caplog):
    """
    Only the outgoing response was ever logged, at INFO — the incoming request (full
    slot values, AudioPlayer event fields) had to be inferred from that, which is what
    made the last playback-stall bug slow to pin down. It should now be logged too, at
    DEBUG so it doesn't show up at the normal INFO level by default.
    """
    _stub_plex_artist_and_tracks(requests_mock)
    requests_mock.get(_plex_url('/library/parts/2/1/higher.mp3'), content=b'higher-bytes')
    requests_mock.get(_plex_url('/library/parts/2/2/sacrifice.mp3'), content=b'sacrifice-bytes')
    envelope = play_music_envelope(artist='Creed')

    with caplog.at_level('INFO'):
        flask_client.post('/skill', json=envelope)
    assert not any('Request from Alexa' in r.message for r in caplog.records)

    caplog.clear()
    with caplog.at_level('DEBUG'):
        flask_client.post('/skill', json=envelope)
    assert any(
        r.message.startswith('Request from Alexa:') and '"PlayMusicIntent"' in r.message
        for r in caplog.records
    )


def test_play_artist_end_to_end(flask_client, requests_mock, plex_token):
    """
    "Alexa, ask Plex to play the artist Creed" -> skill searches (fake) Plex, returns
    an AudioPlayer.Play directive with a signed URL -> Alexa "fetches" that URL -> our
    proxy attaches the real token server-side and streams back (fake) Plex's audio.
    """
    _stub_plex_artist_and_tracks(requests_mock)
    # get_artist_tracks shuffles, so either track can end up first — stub both files.
    requests_mock.get(
        _plex_url('/library/parts/2/1/higher.mp3'),
        content=b'--fake-mp3-bytes-for-higher--',
        headers={'Content-Type': 'audio/mpeg'},
    )
    requests_mock.get(
        _plex_url('/library/parts/2/2/sacrifice.mp3'),
        content=b'--fake-mp3-bytes-for-sacrifice--',
        headers={'Content-Type': 'audio/mpeg'},
    )

    resp = flask_client.post('/skill', json=play_music_envelope(artist='Creed'))
    assert resp.status_code == 200
    body = resp.get_json()

    # The real Plex token must never appear anywhere in what Alexa receives.
    assert plex_token not in json.dumps(body)

    stream = _extract_play_directive(body)
    assert stream['url'].startswith(f'https://{plex_client.PUBLIC_HOSTNAME}/stream/')

    current_track = skill_queue.get_current_track(USER_ID)
    expected_bytes = b'--fake-mp3-bytes-for-higher--' if 'higher' in current_track['stream_key'] \
        else b'--fake-mp3-bytes-for-sacrifice--'

    # Now simulate Alexa's AudioPlayer actually fetching that URL.
    audio_resp = flask_client.get(_path_from_public_url(stream['url']))
    assert audio_resp.status_code == 200
    assert audio_resp.data == expected_bytes

    # And confirm the *server* attached the real token to the upstream Plex request —
    # it just never went anywhere Alexa (or this test, playing Alexa) could see it.
    upstream_request = requests_mock.request_history[-1]
    assert upstream_request.headers['X-Plex-Token'] == plex_token


def test_play_artist_with_ampersand_in_name_end_to_end(flask_client, requests_mock, plex_token):
    """
    ask-sdk's speak() wraps whatever text it's given in <speak>...</speak> with no
    XML escaping of its own, so an unescaped artist name like "Mumford & Sons" would
    produce invalid SSML and Alexa would reject the whole response ("There was a
    problem with the requested skill's response"). Confirms handler._ssml_escape is
    applied before text reaches speak().
    """
    requests_mock.get(_plex_url('/library/search'), json=_search_result('600', 'Mumford & Sons', 'artist'))
    requests_mock.get(_plex_url('/library/metadata/600/allLeaves'), json={
        'MediaContainer': {
            'Metadata': [
                _track_metadata('601', 'I Will Wait', 'Mumford & Sons', '/library/parts/6/1/wait.mp3', '/library/metadata/601/thumb/1'),
            ]
        }
    })
    requests_mock.get(
        _plex_url('/library/parts/6/1/wait.mp3'),
        content=b'--fake-mp3-bytes-for-wait--',
        headers={'Content-Type': 'audio/mpeg'},
    )

    resp = flask_client.post('/skill', json=play_music_envelope(artist='Mumford & Sons'))
    assert resp.status_code == 200
    body = resp.get_json()

    ssml = body['response']['outputSpeech']['ssml']
    assert '&amp;' in ssml
    # A bare "&" not part of a recognized entity is invalid XML on its own — this
    # catches any other unescaped call site, not just the one this test happens to hit.
    assert not re.search(r'&(?!amp;|lt;|gt;|#\d+;|#x[0-9a-fA-F]+;)', ssml)
    ET.fromstring(ssml)  # raises ParseError if the SSML isn't well-formed


def test_play_playlist_end_to_end(flask_client, requests_mock, plex_token):
    """
    "Alexa, ask Plex to play the playlist Road Trip" is handled by the dedicated
    PlayPlaylistIntent (AMAZON.SearchQuery slot), not the playlist branch of
    PlayMusicIntent — kept separate so Alexa's NLU can't resolve an unrecognized
    personal playlist name into the AMAZON.MusicGroup-typed artist slot instead.
    """
    requests_mock.get(_plex_url('/playlists/all'), json={
        'MediaContainer': {
            'Metadata': [{'ratingKey': '500', 'title': 'Road Trip', 'playlistType': 'audio'}],
        }
    })
    requests_mock.get(_plex_url('/library/shared/all'), json={'MediaContainer': {}})
    requests_mock.get(_plex_url('/playlists/500/items'), json={
        'MediaContainer': {
            'Metadata': [
                _track_metadata('301', 'Life Is a Highway', 'Rascal Flatts', '/library/parts/3/1/highway.mp3', '/library/metadata/301/thumb/1'),
            ]
        }
    })
    requests_mock.get(
        _plex_url('/library/parts/3/1/highway.mp3'),
        content=b'--fake-mp3-bytes-for-highway--',
        headers={'Content-Type': 'audio/mpeg'},
    )

    resp = flask_client.post('/skill', json=play_playlist_envelope('Road Trip'))
    assert resp.status_code == 200
    body = resp.get_json()
    assert plex_token not in json.dumps(body)

    stream = _extract_play_directive(body)
    assert stream['url'].startswith(f'https://{plex_client.PUBLIC_HOSTNAME}/stream/')

    audio_resp = flask_client.get(_path_from_public_url(stream['url']))
    assert audio_resp.status_code == 200
    assert audio_resp.data == b'--fake-mp3-bytes-for-highway--'


def test_shuffle_playlist_end_to_end(flask_client, requests_mock, plex_token):
    """
    "Alexa, ask Plex to shuffle the playlist Road Trip" is a distinct
    ShufflePlaylistIntent from PlayPlaylistIntent — the slot alone can't carry
    "shuffle vs. play in order", so it needs its own intent, same as
    ShuffleArtistIntent vs. PlayMusicIntent's artist branch. Track-order
    randomization itself is covered at the client level
    (test_resolve_play_request_playlist_shuffle_randomizes_order); this proves
    the intent is wired up end-to-end and speaks "Shuffling", not "Playing".
    """
    requests_mock.get(_plex_url('/playlists/all'), json={
        'MediaContainer': {
            'Metadata': [{'ratingKey': '500', 'title': 'Road Trip', 'playlistType': 'audio'}],
        }
    })
    requests_mock.get(_plex_url('/library/shared/all'), json={'MediaContainer': {}})
    requests_mock.get(_plex_url('/playlists/500/items'), json={
        'MediaContainer': {
            'Metadata': [
                _track_metadata('301', 'Life Is a Highway', 'Rascal Flatts', '/library/parts/3/1/highway.mp3', '/library/metadata/301/thumb/1'),
                _track_metadata('302', 'Free Fallin', 'Tom Petty', '/library/parts/3/2/freefallin.mp3', '/library/metadata/302/thumb/1'),
            ]
        }
    })
    requests_mock.get(
        _plex_url('/library/parts/3/1/highway.mp3'),
        content=b'--fake-mp3-bytes-for-highway--',
        headers={'Content-Type': 'audio/mpeg'},
    )
    requests_mock.get(
        _plex_url('/library/parts/3/2/freefallin.mp3'),
        content=b'--fake-mp3-bytes-for-freefallin--',
        headers={'Content-Type': 'audio/mpeg'},
    )

    resp = flask_client.post('/skill', json=shuffle_playlist_envelope('Road Trip'))
    assert resp.status_code == 200
    body = resp.get_json()
    assert plex_token not in json.dumps(body)
    assert 'Shuffling playlist Road Trip' in body['response']['outputSpeech']['ssml']
    assert skill_queue.get_queue_length(USER_ID) == 2

    stream = _extract_play_directive(body)
    audio_resp = flask_client.get(_path_from_public_url(stream['url']))
    assert audio_resp.status_code == 200


def test_playback_nearly_finished_enqueues_next_track_with_working_url(flask_client, requests_mock, plex_token):
    """Proves the token-refresh fix: the *next* track's URL is minted fresh, not stale."""
    _stub_plex_artist_and_tracks(requests_mock)
    requests_mock.get(_plex_url('/library/parts/2/1/higher.mp3'), content=b'higher-bytes')
    requests_mock.get(_plex_url('/library/parts/2/2/sacrifice.mp3'), content=b'sacrifice-bytes')

    play_resp = flask_client.post('/skill', json=play_music_envelope(artist='Creed'))
    first_stream = _extract_play_directive(play_resp.get_json())

    # The current queue's second entry may be either track depending on the shuffle,
    # so read it back from the (fake) session's actual state rather than assuming order.
    current_track = skill_queue.get_current_track(USER_ID)
    next_track = skill_queue.get_next_track(USER_ID)
    assert current_track is not None and next_track is not None

    nearly_finished = flask_client.post(
        '/skill',
        json=audio_player_envelope('AudioPlayer.PlaybackNearlyFinished', token=first_stream['token']),
    )
    assert nearly_finished.status_code == 200
    body = nearly_finished.get_json()
    assert plex_token not in json.dumps(body)

    enqueue_directive = next(
        d for d in body['response']['directives'] if d['type'] == 'AudioPlayer.Play'
    )
    next_stream = enqueue_directive['audioItem']['stream']
    assert next_stream['url'].startswith(f'https://{plex_client.PUBLIC_HOSTNAME}/stream/')
    assert next_stream['url'] != first_stream['url']  # a fresh token, not the same one reused

    # And it actually works — proxies through to the right (fake) Plex file.
    expected_bytes = b'higher-bytes' if 'higher' in next_track['stream_key'] else b'sacrifice-bytes'
    fetch_resp = flask_client.get(_path_from_public_url(next_stream['url']))
    assert fetch_resp.status_code == 200
    assert fetch_resp.data == expected_bytes


def test_playback_nearly_finished_at_end_of_queue_logs_why_nothing_was_enqueued(
    flask_client, requests_mock, caplog
):
    """
    Reaching the end of the queue is a normal outcome (a single-song request, or just
    finishing a shuffle) and the response is correctly empty either way — but it used to
    be silent too, making "queue legitimately ended" indistinguishable in the logs from
    "something went wrong and nothing got enqueued". Should now say which one it is.
    """
    _stub_plex_artist_and_tracks(requests_mock)
    requests_mock.get(_plex_url('/library/parts/2/1/higher.mp3'), content=b'higher-bytes')
    requests_mock.get(_plex_url('/library/parts/2/2/sacrifice.mp3'), content=b'sacrifice-bytes')

    flask_client.post('/skill', json=play_music_envelope(artist='Creed'))

    # Jump straight to the last track so the *next* NearlyFinished has nothing left to give.
    skill_queue.advance_queue(USER_ID)
    last_track = skill_queue.get_current_track(USER_ID)
    last_token = f"plex-track-1-{last_track['rating_key']}"

    with caplog.at_level('INFO'):
        resp = flask_client.post(
            '/skill',
            json=audio_player_envelope('AudioPlayer.PlaybackNearlyFinished', token=last_token),
        )

    assert resp.status_code == 200
    assert not resp.get_json()['response'].get('directives')
    assert any('queue exhausted' in r.message for r in caplog.records)


def test_resume_after_expiry_mints_a_fresh_token_rather_than_reusing_a_dead_one(
    flask_client, requests_mock, plex_token, monkeypatch
):
    """
    Regression test for the original "signed once per queue" bug: resuming a long-paused
    track must not replay a URL signed hours ago.
    """
    _stub_plex_artist_and_tracks(requests_mock)
    requests_mock.get(_plex_url('/library/parts/2/1/higher.mp3'), content=b'higher-bytes')
    requests_mock.get(_plex_url('/library/parts/2/2/sacrifice.mp3'), content=b'sacrifice-bytes')

    flask_client.post('/skill', json=play_music_envelope(artist='Creed'))

    # Force the app's configured TTL down to something we can trivially outlive,
    # simulating "paused long enough for the original link to have expired".
    import app as app_module
    monkeypatch.setattr(app_module, 'STREAM_TOKEN_TTL', 1)
    import time
    time.sleep(1.2)

    resume_resp = flask_client.post('/skill', json=audio_player_envelope('AudioPlayer.PlaybackStopped', token='irrelevant'))
    assert resume_resp.status_code == 200  # PlaybackStopped just records offset, doesn't fail

    resume_intent = flask_client.post('/skill', json={
        'version': '1.0',
        'session': {
            'new': False,
            'sessionId': 'amzn1.echo-api.session.test-session-id',
            'application': {'applicationId': 'amzn1.ask.skill.test-skill-id'},
            'user': {'userId': USER_ID},
        },
        'context': audio_player_envelope('AudioPlayer.PlaybackStopped', token='x')['context'],
        'request': {
            'type': 'IntentRequest',
            'requestId': 'amzn1.echo-api.request.resume',
            'timestamp': '2026-08-27T13:00:00Z',
            'locale': 'en-US',
            'intent': {'name': 'AMAZON.ResumeIntent', 'confirmationStatus': 'NONE', 'slots': {}},
        },
    })
    assert resume_intent.status_code == 200
    body = resume_intent.get_json()
    stream = _extract_play_directive(body)

    # The freshly-minted resume URL must work even though the original TTL already elapsed.
    fetch_resp = flask_client.get(_path_from_public_url(stream['url']))
    assert fetch_resp.status_code == 200


# ── Plex "Now Playing" timeline reporting ───────────────────────────────────

def _timeline_requests(requests_mock):
    return [
        r for r in requests_mock.request_history
        if r.path == '/:/timeline'
    ]


def _start_playing(flask_client, requests_mock):
    """Play the artist, then have "Alexa" report that playback started."""
    _stub_plex_artist_and_tracks(requests_mock)
    requests_mock.get(_plex_url('/:/timeline'), status_code=200)
    play_resp = flask_client.post('/skill', json=play_music_envelope(artist='Creed'))
    stream = _extract_play_directive(play_resp.get_json())
    started = flask_client.post(
        '/skill', json=audio_player_envelope('AudioPlayer.PlaybackStarted', token=stream['token']),
    )
    assert started.status_code == 200
    return stream, skill_queue.get_current_track(USER_ID)


def test_playback_started_reports_the_echo_as_playing_in_plex(flask_client, requests_mock, plex_token):
    from alexa_envelopes import DEVICE_ID
    from skill.timeline import client_identity

    _, track = _start_playing(flask_client, requests_mock)

    reports = _timeline_requests(requests_mock)
    assert len(reports) == 1
    report = reports[0]
    assert report.qs['state'] == ['playing']
    assert report.qs['ratingkey'] == [track['rating_key']]
    assert report.qs['time'] == ['0']
    assert report.qs['duration'] == ['210000']
    assert report.headers['X-Plex-Client-Identifier'] == client_identity(DEVICE_ID)[0]
    assert report.headers['X-Plex-Token'] == plex_token
    # The raw Alexa device and user IDs stay inside the container.
    for r in requests_mock.request_history:
        assert DEVICE_ID not in r.url and DEVICE_ID not in json.dumps(dict(r.headers))
        assert USER_ID not in r.url


def test_pause_resume_finish_lifecycle_reaches_plex_in_order(flask_client, requests_mock):
    stream, track = _start_playing(flask_client, requests_mock)
    token = stream['token']

    # Heartbeat while playing keeps the Plex session alive.
    from skill.timeline import reporter
    reporter.tick()

    flask_client.post('/skill', json=audio_player_envelope('AudioPlayer.PlaybackStopped', token=token, offset_ms=42_000))
    flask_client.post('/skill', json=audio_player_envelope('AudioPlayer.PlaybackStarted', token=token, offset_ms=42_000))
    flask_client.post('/skill', json=audio_player_envelope('AudioPlayer.PlaybackFinished', token=token, offset_ms=209_000))

    states = [(r.qs['state'][0], r.qs['time'][0]) for r in _timeline_requests(requests_mock)]
    assert states[0] == ('playing', '0')
    assert states[1][0] == 'playing'  # heartbeat
    assert states[2:] == [('paused', '42000'), ('playing', '42000'), ('stopped', '210000')]
    assert reporter.sessions() == {}


def test_next_track_starting_stops_the_previous_one_in_plex(flask_client, requests_mock):
    stream, first = _start_playing(flask_client, requests_mock)
    nearly = flask_client.post(
        '/skill', json=audio_player_envelope('AudioPlayer.PlaybackNearlyFinished', token=stream['token']),
    )
    next_stream = _extract_play_directive(nearly.get_json())
    flask_client.post('/skill', json=audio_player_envelope('AudioPlayer.PlaybackFinished', token=stream['token']))
    flask_client.post('/skill', json=audio_player_envelope('AudioPlayer.PlaybackStarted', token=next_stream['token']))

    second = skill_queue.get_current_track(USER_ID)
    assert second['rating_key'] != first['rating_key']
    reports = [(r.qs['ratingkey'][0], r.qs['state'][0]) for r in _timeline_requests(requests_mock)]
    assert reports == [
        (first['rating_key'], 'playing'),
        (first['rating_key'], 'stopped'),
        (second['rating_key'], 'playing'),
    ]


def test_cancel_stops_the_plex_session(flask_client, requests_mock):
    from alexa_envelopes import intent_envelope
    _start_playing(flask_client, requests_mock)

    resp = flask_client.post('/skill', json=intent_envelope('AMAZON.CancelIntent'))
    assert resp.status_code == 200
    assert [r.qs['state'][0] for r in _timeline_requests(requests_mock)] == ['playing', 'stopped']


def test_playback_failed_stops_the_plex_session(flask_client, requests_mock):
    stream, track = _start_playing(flask_client, requests_mock)
    envelope = audio_player_envelope('AudioPlayer.PlaybackFailed', token=stream['token'])
    envelope['request']['error'] = {'type': 'MEDIA_ERROR_UNKNOWN', 'message': 'boom'}
    envelope['request']['currentPlaybackState'] = {
        'token': stream['token'], 'offsetInMilliseconds': 1234, 'playerActivity': 'PLAYING',
    }
    flask_client.post('/skill', json=envelope)

    reports = [(r.qs['state'][0], r.qs['time'][0]) for r in _timeline_requests(requests_mock)]
    assert reports == [('playing', '0'), ('stopped', '1234')]


def test_events_with_unknown_tokens_are_not_reported(flask_client, requests_mock):
    _stub_plex_artist_and_tracks(requests_mock)
    requests_mock.get(_plex_url('/:/timeline'), status_code=200)
    flask_client.post('/skill', json=play_music_envelope(artist='Creed'))

    for token in ('irrelevant', 'plex-track-0-999999', 'plex-track-notanumber-201', 'plex-track-7-201'):
        resp = flask_client.post('/skill', json=audio_player_envelope('AudioPlayer.PlaybackStarted', token=token))
        assert resp.status_code == 200
    assert _timeline_requests(requests_mock) == []


def test_plex_timeline_failure_does_not_break_the_skill_response(flask_client, requests_mock):
    _stub_plex_artist_and_tracks(requests_mock)
    requests_mock.get(_plex_url('/:/timeline'), status_code=500)
    play_resp = flask_client.post('/skill', json=play_music_envelope(artist='Creed'))
    token = _extract_play_directive(play_resp.get_json())['token']

    for event in ('PlaybackStarted', 'PlaybackStopped', 'PlaybackFinished'):
        resp = flask_client.post('/skill', json=audio_player_envelope(f'AudioPlayer.{event}', token=token))
        assert resp.status_code == 200
        assert 'Sorry' not in json.dumps(resp.get_json())
    # Finished still advanced the queue.
    assert skill_queue.get_queue_index(USER_ID) == 1


def test_reporting_can_be_turned_off(flask_client, requests_mock, monkeypatch):
    from skill.timeline import reporter
    monkeypatch.setattr(reporter, 'enabled', False)
    _start_playing(flask_client, requests_mock)
    assert _timeline_requests(requests_mock) == []
