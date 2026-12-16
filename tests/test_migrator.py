"""
test_migrator.py — Unit tests for playlist-migrate.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from playlist_migrate.exceptions import (
    InvalidConfigurationError,
    NetworkError,
    RateLimitError,
)
from playlist_migrate.migrator import PlaylistMigrator
from playlist_migrate.models import (
    MigrationResult,
    Playlist,
    SpotifyPlaylist,
    Track,
)
from playlist_migrate.providers import SpotifyClient, YTMusicClient

# ---------------------------------------------------------------------------
# Helper factories
# ---------------------------------------------------------------------------


def make_track(
    title: str = "Song",
    artist: str = "Artist",
    isrc: str | None = None,
    video_id: str | None = None,
    spotify_id: str | None = None,
) -> Track:
    return Track(
        title=title,
        artists=[artist],
        album="Album",
        duration_ms=200_000,
        isrc=isrc,
        video_id=video_id,
        spotify_id=spotify_id,
    )


def make_playlist(
    name: str = "My Playlist",
    tracks: list[Track] | None = None,
    source: str = "Spotify",
) -> Playlist:
    return Playlist(
        id="pl_001",
        name=name,
        description="Test playlist",
        source=source,
        tracks=tracks or [],
    )


# ---------------------------------------------------------------------------
# Track tests
# ---------------------------------------------------------------------------


class TestTrack:
    def test_artist_name_single(self) -> None:
        t = make_track(artist="Queen")
        assert t.artist_name == "Queen"

    def test_artist_name_multiple(self) -> None:
        t = Track(
            title="Song",
            artists=["Artist A", "Artist B"],
            album="Album",
            duration_ms=0,
        )
        assert t.artist_name == "Artist A, Artist B"

    def test_search_query(self) -> None:
        t = make_track(title="Bohemian Rhapsody", artist="Queen")
        assert t.search_query == "Queen - Bohemian Rhapsody"

    def test_display_name(self) -> None:
        t = make_track(title="Bohemian Rhapsody", artist="Queen")
        assert t.display_name == "Queen — Bohemian Rhapsody"

    def test_search_query_no_artists(self) -> None:
        t = Track(title="Unknown", artists=[], album="", duration_ms=0)
        assert t.search_query == "Unknown"


# ---------------------------------------------------------------------------
# SpotifyPlaylist alias
# ---------------------------------------------------------------------------


class TestSpotifyPlaylistAlias:
    def test_alias_is_playlist(self) -> None:
        """SpotifyPlaylist must still be usable as a Playlist alias."""
        pl = SpotifyPlaylist(
            id="abc",
            name="Legacy",
            description="",
            source="Spotify",
        )
        assert isinstance(pl, Playlist)


# ---------------------------------------------------------------------------
# SpotifyClient static helpers
# ---------------------------------------------------------------------------


class TestSpotifyClientHelpers:
    def test_extract_playlist_id_from_url(self) -> None:
        url = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc"
        assert SpotifyClient.extract_playlist_id(url) == "37i9dQZF1DXcBWIGoYBM5M"

    def test_extract_playlist_id_raw(self) -> None:
        raw = "37i9dQZF1DXcBWIGoYBM5M"
        assert SpotifyClient.extract_playlist_id(raw) == raw


# ---------------------------------------------------------------------------
# MigrationResult
# ---------------------------------------------------------------------------


class TestMigrationResult:
    def test_success_rate_with_skips(self) -> None:
        result = MigrationResult(
            playlist_name="Test",
            target_playlist_id="PL001",
            direction="Spotify → YouTube Music",
            total_tracks=10,
            migrated_count=6,
            skipped_count=2,
        )
        # 6 added + 2 skipped = 8 / 10 = 80 %
        assert result.success_rate == pytest.approx(80.0)

    def test_success_rate_zero_total(self) -> None:
        result = MigrationResult(
            playlist_name="Empty",
            target_playlist_id="",
            direction="YouTube Music → Spotify",
            total_tracks=0,
            migrated_count=0,
        )
        assert result.success_rate == 0.0


# ---------------------------------------------------------------------------
# YTMusicClient header parsing
# ---------------------------------------------------------------------------


class TestYTMusicClientHeaders:
    def test_parse_curl_headers(self) -> None:
        curl_text = (
            "curl 'https://music.youtube.com/youtubei/v1/browse?key=123' \\\n"
            "  -H 'cookie: VISITOR_INFO1_LIVE=xyz;' \\\n"
            "  -H 'x-goog-authuser: 0'\n"
        )
        headers = YTMusicClient.parse_raw_or_curl_headers(curl_text)
        assert headers.get("cookie") == "VISITOR_INFO1_LIVE=xyz;"
        assert headers.get("x-goog-authuser") == "0"

    def test_parse_raw_headers(self) -> None:
        raw = "cookie: session=abc\nx-goog-authuser: 1\n"
        headers = YTMusicClient.parse_raw_or_curl_headers(raw)
        assert headers.get("cookie") == "session=abc"
        assert headers.get("x-goog-authuser") == "1"


# ---------------------------------------------------------------------------
# PlaylistMigrator — Generic tests
# ---------------------------------------------------------------------------


class TestMigratorGeneric:
    """Tests for generic migrate with mocked clients."""

    def _make_migrator(self, mock_sp: MagicMock, mock_yt: MagicMock) -> PlaylistMigrator:
        return PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})

    @pytest.mark.asyncio
    async def test_new_playlist_created_and_tracks_added(self, mock_sp: MagicMock, mock_yt: MagicMock) -> None:
        tracks = [
            make_track("Song A", isrc="ISRC001"),
            make_track("Song B"),
        ]
        source_pl = make_playlist(name="My Spotify PL", tracks=tracks)

        mock_sp.get_playlist.return_value = source_pl

        mock_yt.search_track.side_effect = ["vid001", "vid002"]
        mock_yt.get_existing_playlist.return_value = None  # no existing playlist
        mock_yt.create_playlist.return_value = "PL_NEW"

        migrator = self._make_migrator(mock_sp, mock_yt)
        result = await migrator.migrate(source_id="spotify", target_id="ytmusic", playlist_identifier="abc")

        assert result.direction == "Spotify → Ytmusic"
        assert result.target_playlist_id == "PL_NEW"
        assert result.migrated_count == 2
        assert result.skipped_count == 0
        mock_yt.add_tracks.assert_called_once_with(playlist_id="PL_NEW", track_ids=["vid001", "vid002"])

    @pytest.mark.asyncio
    async def test_existing_playlist_skips_duplicates(self, mock_sp: MagicMock, mock_yt: MagicMock) -> None:
        tracks = [
            make_track("Song A"),
            make_track("Song B"),
        ]
        source_pl = make_playlist(name="Road Trip", tracks=tracks)

        # Existing playlist has Song A already (mock its video_id)
        existing_track = make_track("Song A", video_id="vid001")
        existing_pl = make_playlist(name="Road Trip", source="YouTube Music", tracks=[existing_track])
        existing_pl.id = "PL_EXISTING"

        mock_sp.get_playlist.return_value = source_pl

        mock_yt.search_track.side_effect = ["vid001", "vid002"]
        mock_yt.get_existing_playlist.return_value = existing_pl

        migrator = self._make_migrator(mock_sp, mock_yt)
        result = await migrator.migrate(source_id="spotify", target_id="ytmusic", playlist_identifier="abc")

        assert result.migrated_count == 1
        assert result.skipped_count == 1
        mock_yt.add_tracks.assert_called_once_with(playlist_id="PL_EXISTING", track_ids=["vid002"])

    @pytest.mark.asyncio
    async def test_empty_source_playlist_returns_zero_result(self, mock_sp: MagicMock, mock_yt: MagicMock) -> None:
        empty_pl = make_playlist(name="Empty", tracks=[])
        mock_sp.get_playlist.return_value = empty_pl

        migrator = self._make_migrator(mock_sp, mock_yt)
        result = await migrator.migrate(source_id="spotify", target_id="ytmusic", playlist_identifier="url")

        assert result.total_tracks == 0
        assert result.migrated_count == 0
        assert result.skipped_count == 0
        mock_yt.create_playlist.assert_not_called()

    @pytest.mark.asyncio
    async def test_ytmusic_to_spotify_skips_duplicates(self, mock_sp: MagicMock, mock_yt: MagicMock) -> None:
        tracks = [
            make_track("Song X", spotify_id="aaa"),
            make_track("Song Y", spotify_id="bbb"),
        ]
        source_pl = make_playlist(name="Chill Vibes", tracks=tracks, source="YouTube Music")

        existing_track = make_track("Song X", spotify_id="aaa")
        existing_sp_pl = Playlist(
            id="sp_existing",
            name="Chill Vibes",
            description="",
            source="Spotify",
            tracks=[existing_track],
        )

        mock_yt.get_playlist.return_value = source_pl

        mock_sp.search_track.side_effect = [
            "spotify:track:aaa",
            "spotify:track:bbb",
        ]
        mock_sp.get_existing_playlist.return_value = existing_sp_pl

        migrator = self._make_migrator(mock_sp, mock_yt)
        result = await migrator.migrate(source_id="ytmusic", target_id="spotify", playlist_identifier="PL_SOURCE")

        assert result.migrated_count == 1
        assert result.skipped_count == 1
        # Only bbb should be added
        mock_sp.add_tracks.assert_called_once_with(
            playlist_id="sp_existing",
            track_ids=["spotify:track:bbb"],
        )


class TestRateLimitingAndExceptions:
    """Tests for rate limiting and exceptions."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exception_type", [RateLimitError, NetworkError])
    async def test_retry_on_exception(self, mock_sp: MagicMock, mock_yt: MagicMock, exception_type: Exception) -> None:
        """Test that the migrator gracefully retries and eventually fails on repeated exceptions."""
        tracks = [make_track("Song X")]
        source_pl = make_playlist(name="My Spotify PL", tracks=tracks)
        mock_sp.get_playlist.return_value = source_pl

        # We need search_track to throw the exception
        mock_yt.search_track.side_effect = exception_type("Test error")
        mock_yt.get_existing_playlist.return_value = None
        mock_yt.create_playlist.return_value = "PL_NEW"

        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})

        result = await migrator.migrate(source_id="spotify", target_id="ytmusic", playlist_identifier="abc")

        # It should report as failed
        assert len(result.failed_tracks) == 1
        assert result.migrated_count == 0
        assert mock_yt.search_track.call_count == 3


class TestLikedSongsMigration:
    """Tests for migrating user's Liked Songs library."""

    @pytest.mark.asyncio
    async def test_migrate_liked_songs_spotify_to_ytmusic_native(self, mock_sp: MagicMock, mock_yt: MagicMock) -> None:
        liked_pl = make_playlist(
            name="Tus Me Gusta",
            tracks=[make_track("Liked Song 1", "Artist 1"), make_track("Liked Song 2", "Artist 2")],
            source="Spotify",
        )
        mock_sp.get_liked_songs.return_value = liked_pl
        mock_yt.get_liked_songs.return_value = make_playlist(
            name="Música que te gusta", tracks=[], source="YouTube Music"
        )
        mock_yt.search_track.side_effect = ["vid_1", "vid_2"]

        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})
        result = await migrator.migrate(
            source_id="spotify",
            target_id="ytmusic",
            liked_songs=True,
            target_name=None,
        )

        mock_sp.get_liked_songs.assert_called_once()
        mock_yt.get_liked_songs.assert_called_once()
        mock_yt.add_liked_songs.assert_called_once_with(track_ids=["vid_1", "vid_2"])
        assert result.migrated_count == 2
        assert result.target_playlist_id == "LM"

    @pytest.mark.asyncio
    async def test_migrate_liked_songs_ytmusic_to_spotify_native(self, mock_sp: MagicMock, mock_yt: MagicMock) -> None:
        liked_pl = make_playlist(
            name="Música que te gusta",
            tracks=[make_track("YT Fav 1", "Artist A")],
            source="YouTube Music",
        )
        mock_yt.get_liked_songs.return_value = liked_pl
        mock_sp.get_liked_songs.return_value = make_playlist(name="Tus Me Gusta", tracks=[], source="Spotify")
        mock_sp.search_track.return_value = "spotify:track:sp_fav_1"

        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})
        result = await migrator.migrate(
            source_id="ytmusic",
            target_id="spotify",
            liked_songs=True,
            target_name=None,
        )

        mock_yt.get_liked_songs.assert_called_once()
        mock_sp.get_liked_songs.assert_called_once()
        mock_sp.add_liked_songs.assert_called_once_with(track_ids=["spotify:track:sp_fav_1"])
        assert result.migrated_count == 1
        assert result.target_playlist_id == "liked_songs"

    @pytest.mark.asyncio
    async def test_migrate_liked_songs_skips_duplicates(self, mock_sp: MagicMock, mock_yt: MagicMock) -> None:
        source_tracks = [
            make_track("Song 1", "Artist 1", isrc="ISRC1", video_id="vid_1"),
            make_track("Song 2", "Artist 2", isrc="ISRC2", video_id="vid_2"),
        ]
        liked_pl = make_playlist(name="Tus Me Gusta", tracks=source_tracks, source="Spotify")
        mock_sp.get_liked_songs.return_value = liked_pl

        # Target already has Song 1
        existing_target_tracks = [
            make_track("Song 1", "Artist 1", isrc="ISRC1", video_id="vid_1"),
        ]
        mock_yt.get_liked_songs.return_value = make_playlist(
            name="Música que te gusta", tracks=existing_target_tracks, source="YouTube Music"
        )
        mock_yt.search_track.side_effect = ["vid_1", "vid_2"]

        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})
        result = await migrator.migrate(
            source_id="spotify",
            target_id="ytmusic",
            liked_songs=True,
            target_name=None,
        )

        assert result.migrated_count == 1
        assert result.skipped_count == 1
        mock_yt.add_liked_songs.assert_called_once_with(track_ids=["vid_2"])

    @pytest.mark.asyncio
    async def test_migrate_liked_songs_with_custom_name_creates_playlist(
        self, mock_sp: MagicMock, mock_yt: MagicMock
    ) -> None:
        liked_pl = make_playlist(
            name="Tus Me Gusta",
            tracks=[make_track("Liked Song 1", "Artist 1")],
            source="Spotify",
        )
        mock_sp.get_liked_songs.return_value = liked_pl
        mock_yt.search_track.return_value = "vid_1"
        mock_yt.get_existing_playlist.return_value = None
        mock_yt.create_playlist.return_value = "PL_CUSTOM"

        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})
        result = await migrator.migrate(
            source_id="spotify",
            target_id="ytmusic",
            liked_songs=True,
            target_name="Mis Favoritas",
        )

        mock_yt.create_playlist.assert_called_once_with(
            title="Mis Favoritas",
            description="Migrated from Spotify playlist: Tus Me Gusta. Test playlist",
        )
        mock_yt.add_tracks.assert_called_once_with(
            playlist_id="PL_CUSTOM",
            track_ids=["vid_1"],
        )
        assert result.migrated_count == 1
        assert result.playlist_name == "Mis Favoritas"
        assert result.target_playlist_id == "PL_CUSTOM"

    @pytest.mark.asyncio
    async def test_migrate_missing_playlist_id_and_not_liked_songs_raises_error(
        self, mock_sp: MagicMock, mock_yt: MagicMock
    ) -> None:
        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})
        with pytest.raises(InvalidConfigurationError, match="Either playlist_identifier or liked_songs=True"):
            await migrator.migrate(
                source_id="spotify",
                target_id="ytmusic",
                playlist_identifier=None,
                liked_songs=False,
            )

    @pytest.mark.asyncio
    async def test_migrate_uploads_cover_when_supported_and_ignores_failure(
        self, mock_sp: MagicMock, mock_yt: MagicMock
    ) -> None:
        source_pl = make_playlist(name="With Cover", tracks=[make_track("Song 1", "Artist 1")], source="YouTube Music")
        source_pl.cover_url = "https://example.com/cover.jpg"
        mock_yt.get_playlist.return_value = source_pl
        mock_sp.search_track.return_value = "spotify:track:1"
        mock_sp.get_existing_playlist.return_value = None
        mock_sp.create_playlist.return_value = "sp_pl_1"
        mock_sp.upload_cover_image.side_effect = RuntimeError("upload failed")

        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})
        result = await migrator.migrate(source_id="ytmusic", target_id="spotify", playlist_identifier="yt_pl_1")

        mock_sp.upload_cover_image.assert_called_once_with(
            playlist_id="sp_pl_1",
            image_url="https://example.com/cover.jpg",
        )
        assert result.migrated_count == 1

    @pytest.mark.asyncio
    async def test_migrate_skips_cover_upload_when_provider_lacks_support(
        self, mock_sp: MagicMock, mock_yt: MagicMock
    ) -> None:
        source_pl = make_playlist(name="With Cover", tracks=[make_track("Song 1", "Artist 1")], source="Spotify")
        source_pl.cover_url = "https://example.com/cover.jpg"
        mock_sp.get_playlist.return_value = source_pl
        mock_yt.search_track.return_value = "vid_1"
        mock_yt.get_existing_playlist.return_value = None
        mock_yt.create_playlist.return_value = "yt_pl_1"
        del mock_yt.upload_cover_image

        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})
        result = await migrator.migrate(source_id="spotify", target_id="ytmusic", playlist_identifier="sp_pl_1")

        assert result.migrated_count == 1


class TestWithRetries:
    def test_invalid_max_retries_raises_value_error(self) -> None:
        from playlist_migrate.utils import with_retries

        with pytest.raises(ValueError, match="max_retries must be >= 1"):
            with_retries(max_retries=0)

    @pytest.mark.asyncio
    async def test_single_attempt_no_retry(self) -> None:
        from playlist_migrate.exceptions import NetworkError
        from playlist_migrate.utils import with_retries

        calls = 0

        @with_retries(max_retries=1, base_delay=0.0)
        async def fail_once() -> None:
            nonlocal calls
            calls += 1
            raise NetworkError("boom")

        with pytest.raises(NetworkError, match="boom"):
            await fail_once()
        assert calls == 1


class TestMigratorEdgeCases:
    @pytest.mark.asyncio
    async def test_sync_mode_replaces_playlist_and_reports_zero_skipped(
        self, mock_sp: MagicMock, mock_yt: MagicMock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        source_pl = make_playlist(name="Sync PL", tracks=[make_track("Song 1", "Artist 1")])
        mock_sp.get_playlist.return_value = source_pl
        mock_yt.search_track.return_value = "vid_1"
        existing_pl = make_playlist(name="Sync PL", tracks=[make_track("Old", "Old")], source="YouTube Music")
        existing_pl.id = "yt_sync_1"
        mock_yt.get_existing_playlist.return_value = existing_pl

        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})
        result = await migrator.migrate(source_id="spotify", target_id="ytmusic", playlist_identifier="sp_1", sync=True)

        mock_yt.clear_playlist.assert_called_once_with("yt_sync_1")
        mock_yt.add_tracks.assert_called_once_with(playlist_id="yt_sync_1", track_ids=["vid_1"])
        assert result.migrated_count == 1
        assert result.skipped_count == 0
        assert "[1/1]" in capsys.readouterr().out

    @pytest.mark.asyncio
    async def test_duplicate_detection_by_id_isrc_and_name_independently(
        self, mock_sp: MagicMock, mock_yt: MagicMock
    ) -> None:
        source_tracks = [
            make_track("Renamed A", "Other A", isrc="NEW_1"),
            make_track("Renamed B", "Other B", isrc="DUP_ISRC"),
            make_track("Existing Name", "Same Artist", isrc=None),
            make_track("Missing Track", "Missing Artist"),
            make_track("Brand New", "New Artist", isrc="NEW_2"),
        ]
        source_pl = make_playlist(name="Mix", tracks=source_tracks, source="YouTube Music")
        existing_pl = Playlist(
            id="sp_mix",
            name="Mix",
            description="",
            source="Spotify",
            tracks=[
                make_track("Orig A", "Orig Artist A", isrc="OLD_1", spotify_id="raw_id_1"),
                make_track("Orig B", "Orig Artist B", isrc="DUP_ISRC", spotify_id="other_sp"),
                make_track("Existing Name", "Same Artist", isrc=None, spotify_id="other_sp_2"),
            ],
        )
        mock_yt.get_playlist.return_value = source_pl
        mock_sp.get_existing_playlist.return_value = existing_pl
        mock_sp.search_track.side_effect = [
            "spotify:track:raw_id_1",
            "spotify:track:new_for_isrc",
            "spotify:track:new_for_name",
            None,
            "spotify:track:brand_new",
        ]

        migrator = PlaylistMigrator(providers={"spotify": mock_sp, "ytmusic": mock_yt})
        result = await migrator.migrate(source_id="ytmusic", target_id="spotify", playlist_identifier="yt_mix")

        mock_sp.add_tracks.assert_called_once_with(
            playlist_id="sp_mix",
            track_ids=["spotify:track:brand_new"],
        )
        assert result.migrated_count == 1
        assert result.skipped_count == 3
        assert len(result.failed_tracks) == 1
