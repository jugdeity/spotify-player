import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app import media


class MediaManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name, initial in (("_smtc_ok", True), ("_manager_task", None), ("_manager_retry_at", None),
                              ("_last_spotify_track", None), ("_spotify_paused_task", None),
                              ("_spotify_paused_inflight", None)):
            state = patch.object(media, name, initial)
            state.start()
            self.addCleanup(state.stop)

    async def test_concurrent_reads_share_manager_and_keep_reading_live_sessions(self):
        spotify = SimpleNamespace(source_app_user_model_id="Spotify.exe")
        other = SimpleNamespace(source_app_user_model_id="Other.exe")
        manager = Mock()
        manager.get_sessions.return_value = [other, spotify]
        manager.get_current_session.return_value = other
        request = AsyncMock(return_value=manager)

        with patch.object(media, "Manager", SimpleNamespace(request_async=request)):
            sessions = await asyncio.gather(media._spotify_session(), media._session(), media._spotify_session())
            self.assertEqual(sessions, [spotify, other, spotify])

            manager.get_sessions.return_value = [other]
            manager.get_current_session.return_value = spotify
            self.assertIsNone(await media._spotify_session())
            self.assertIs(await media._session(), spotify)

        request.assert_awaited_once()

    async def test_completed_manager_error_can_retry_after_cooldown(self):
        session = Mock()
        manager = Mock()
        manager.get_current_session.return_value = session
        request = AsyncMock(side_effect=[OSError("temporary media service error"), manager])
        clock = Mock(return_value=100)
        with (patch.object(media, "Manager", SimpleNamespace(request_async=request)),
              patch.object(media, "time", SimpleNamespace(monotonic=clock))):
            self.assertEqual(await asyncio.gather(media._session(), media._session()), [None, None])
            self.assertIsNone(await media._session())
            request.assert_awaited_once()
            clock.return_value = 110
            self.assertEqual(await asyncio.gather(media._session(), media._session()), [session, session])
        self.assertEqual(request.await_count, 2)

    async def test_stalled_manager_falls_back_to_window_title_without_retrying(self):
        release = asyncio.Event()

        async def stalled():
            await release.wait()
            raise OSError("late media service error")

        request = AsyncMock(side_effect=stalled)
        with (patch.object(media, "Manager", SimpleNamespace(request_async=request)),
              patch.object(media, "_spotify_title", return_value="Artist - Song")):
            results = await asyncio.gather(media._spotify(), media._session(), media._spotify())
            self.assertEqual(results[0], {"app": "Spotify", "title": "Song", "artist": "Artist", "playing": True})
            self.assertIsNone(results[1])
            self.assertEqual(results[2], results[0])
            self.assertEqual(await media._spotify(), results[0])

            release.set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)

        self.assertFalse(media._smtc_ok)
        request.assert_awaited_once()

    async def test_cold_paused_spotify_restores_track_once(self):
        with (patch.object(media, "_smtc_ok", False), patch.object(media, "_spotify_title", return_value=""),
              patch.object(media.spotify_playlist, "current_song", return_value=("Song", "Artist")) as read):
            first, second = await asyncio.gather(media._spotify(), media._spotify())
            expected = {"app": "Spotify", "title": "Song", "artist": "Artist", "playing": False}
            self.assertEqual((first, second, await media._spotify()), (expected, expected, expected))
        read.assert_called_once_with()

    async def test_paused_spotify_without_track_does_not_repeat_lookup(self):
        with (patch.object(media, "_smtc_ok", False), patch.object(media, "_spotify_title", return_value=""),
              patch.object(media.spotify_playlist, "current_song", return_value=None) as read):
            self.assertIsNone(await media._spotify())
            self.assertIsNone(await media._spotify())
        read.assert_called_once_with()

    async def test_player_restart_does_not_apply_or_duplicate_a_pending_lookup(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def old_lookup(_):
            started.set()
            await release.wait()
            return "Old Song", "Artist"

        with (patch.object(media, "_smtc_ok", False), patch.object(media, "_spotify_title", return_value="") as title,
              patch.object(media.asyncio, "to_thread", side_effect=old_lookup) as read):
            old = asyncio.create_task(media._spotify())
            await started.wait()
            title.return_value = None
            self.assertIsNone(await media._spotify())
            title.return_value = ""
            self.assertIsNone(await media._spotify())
            read.assert_awaited_once()
            release.set()
            self.assertIsNone(await old)

            read.side_effect = None
            read.return_value = "New Song", "Artist"
            self.assertEqual((await media._spotify())["title"], "New Song")
