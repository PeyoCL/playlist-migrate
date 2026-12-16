"""
ytmusic.py — YouTube Music client for playlist-migrate.

Wraps ytmusicapi to provide operations conforming to MusicProvider:

  * Authentication setup via browser-copied headers (setup_headers_auth).
  * Reading playlists from YouTube Music (get_playlist, get_existing_playlist).
  * Searching for tracks (search_track) using a 3-tier strategy.
  * Creating playlists (create_playlist).
  * Adding tracks to playlists (add_tracks).
  * Clearing playlists (clear_playlist).

Authentication:
    YouTube Music does not expose a public OAuth API for personal libraries.
    Instead, ytmusicapi authenticates using the request headers from a logged-in
    Chrome/Edge session exported as a cURL command.  Run:

        playlist-migrate setup-auth --from-file curl.txt

    once to generate ``headers_auth.json``, which is then reused for all
    subsequent operations.

Environment variables:
    YTMUSIC_AUTH_FILE   Path to the headers JSON file
                        (default: "headers_auth.json").
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

from ytmusicapi import YTMusic

from playlist_migrate.exceptions import (
    LikedSongsFetchError,
    LikedSongsModifyError,
    PlaylistFetchError,
    PlaylistModificationError,
    YTMusicAuthError,
)
from playlist_migrate.matching import clean_track_title, score_candidate
from playlist_migrate.models import Playlist, Track

logger = logging.getLogger(__name__)


class YTMusicClient:
    """Client for reading and writing YouTube Music playlists.

    Args:
        auth_filepath: Path to ``headers_auth.json``.  If omitted, the
                       ``YTMUSIC_AUTH_FILE`` env variable is used, falling
                       back to ``"headers_auth.json"`` in the current directory.
    """

    def __init__(self, auth_filepath: str | None = None) -> None:
        self.auth_filepath = auth_filepath or os.getenv("YTMUSIC_AUTH_FILE", "headers_auth.json")
        self.ytmusic: YTMusic | None = None
        self._initialize()

    # ------------------------------------------------------------------
    # Initialization & auth setup
    # ------------------------------------------------------------------

    def _initialize(self) -> None:
        """Initialize YTMusic with browser headers or in read-only mode."""
        auth_path = Path(self.auth_filepath)
        if auth_path.exists():
            logger.info("Initializing YTMusic with auth file: %s", auth_path)
            self.ytmusic = YTMusic(str(auth_path))
        else:
            logger.warning(
                "Auth file '%s' not found. YTMusic initialized in read-only mode (write operations will fail).",
                self.auth_filepath,
            )
            self.ytmusic = YTMusic()

    @staticmethod
    def _curl_to_raw_headers(curl_text: str) -> str:
        """Convert a browser-copied cURL command into raw 'Key: Value' header lines.

        Handles both ``-H``/``--header`` arguments and ``-b``/``--cookie``
        arguments that Chrome sometimes separates.

        Args:
            curl_text: Full cURL command string pasted from Chrome DevTools.

        Returns:
            Newline-separated ``Key: Value`` header block.
        """
        lines: list[str] = []

        for match in re.finditer(r"(?:-H|--header)\s+[\"']([^\"']+)[\"']", curl_text):
            lines.append(match.group(1))

        for match in re.finditer(r"(?:-b|--cookie)\s+[\"']([^\"']+)[\"']", curl_text):
            lines.append(f"cookie: {match.group(1)}")

        return "\n".join(lines)

    @staticmethod
    def parse_raw_or_curl_headers(input_text: str) -> dict:
        """Parse raw header lines or a cURL command into a plain dict.

        Used mainly for validation/testing; actual auth setup delegates
        to ytmusicapi's ``setup_browser``.

        Args:
            input_text: Raw ``Key: Value`` headers or a cURL command string.

        Returns:
            Dict mapping lowercase header names to their values.
        """
        is_curl = re.search(r"(?:-H|--header)\s+[\"']", input_text)
        raw = YTMusicClient._curl_to_raw_headers(input_text) if is_curl else input_text

        headers: dict[str, str] = {}
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith(":"):
                continue
            if ": " in line:
                key, _, val = line.partition(": ")
                headers[key.strip().lower()] = val.strip()
        return headers

    @staticmethod
    def setup_headers_auth(
        output_filepath: str = "headers_auth.json",
        raw_input: str | None = None,
    ) -> None:
        """Generate ``headers_auth.json`` from browser headers or a cURL snippet.

        Accepts raw ``Key: Value`` lines OR a full cURL command copied from
        Chrome/Edge DevTools.  Validates that a ``cookie`` header is present
        before delegating to ytmusicapi's ``setup_browser``.

        Args:
            output_filepath: Destination path for the JSON auth file.
            raw_input:       Header text to process.  If ``None``, the user
                             is prompted to paste headers interactively via
                             stdin (terminated with Ctrl+D).

        Raises:
            ValueError:     If no ``cookie`` header is found in the input.
            RuntimeError:   If ytmusicapi's ``setup_browser`` call fails.
        """
        import sys

        from ytmusicapi.auth.browser import setup_browser

        print("\n--- Setup YouTube Music Authentication ---")

        if not raw_input:
            print(
                "Pega tus cabeceras HTTP (formato 'Clave: Valor') o un comando "
                "cURL completo.\n"
                "👉 Cuando termines, presiona [ENTER] y luego [CTRL+D]:\n"
            )
            raw_input = sys.stdin.read()

        # Convert cURL → raw headers if necessary
        if re.search(r"(?:-H|--header)\s+[\"']", raw_input):
            print("🔄 Detectado formato cURL — convirtiendo a cabeceras raw...")
            raw_input = YTMusicClient._curl_to_raw_headers(raw_input)

        # Validate cookie presence
        headers_preview: dict[str, str] = {}
        for line in raw_input.splitlines():
            if ": " in line:
                k, _, v = line.partition(": ")
                headers_preview[k.strip().lower()] = v.strip()

        if "cookie" not in headers_preview:
            print(
                "\n❌ ERROR: No se encontró la cabecera 'cookie'.\n"
                "   ytmusicapi requiere las cookies de sesión de Google.\n\n"
                "💡 SOLUCIÓN:\n"
                "   1. En Chrome/Edge con music.youtube.com abierto, presiona "
                "Cmd+Option+I.\n"
                "   2. Pestaña Network → filtra por 'browse' → clic derecho → "
                "Copy → Copy as cURL (bash).\n"
                "   3. Guarda el texto copiado:\n"
                "      pbpaste > curl.txt\n"
                "   4. Ejecuta de nuevo:\n"
                "      playlist-migrate setup-auth --from-file curl.txt"
            )
            raise YTMusicAuthError("Missing 'cookie' header. Cannot authenticate with YouTube Music.")

        print(f"✅ Cookie encontrada. Generando '{output_filepath}' via ytmusicapi...")
        try:
            setup_browser(filepath=output_filepath, headers_raw=raw_input)
            print(f"✅ Autenticación guardada exitosamente en '{output_filepath}'.")
        except Exception as err:
            raise YTMusicAuthError(f"ytmusicapi setup_browser failed: {err}") from err

    # ------------------------------------------------------------------
    # Read operations (used when migrating Spotify → YTMusic)
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_duration_seconds(item: dict) -> int:
        """Extract track duration in seconds from a YTMusic result item."""
        if item.get("duration_seconds"):
            return int(item["duration_seconds"])
        raw_duration = item.get("duration")
        if not raw_duration:
            return 0
        parts = str(raw_duration).split(":")
        if len(parts) not in (2, 3):
            return 0
        try:
            total = 0
            for part in parts:
                total = total * 60 + int(part)
            return total
        except ValueError:
            return 0

    @classmethod
    def _evaluate_search_results(cls, results: list, track: Track) -> tuple[str | None, float]:
        best_vid: str | None = None
        best_score = 0.0
        for item in results:
            vid = item.get("videoId")
            if not vid:
                continue
            c_title = item.get("title") or ""
            c_artists = [a.get("name", "") for a in item.get("artists", []) if isinstance(a, dict) and a.get("name")]
            score = score_candidate(
                candidate_title=c_title,
                candidate_artists=c_artists,
                target_title=track.title,
                target_artists=track.artists,
                target_duration_ms=track.duration_ms,
                candidate_duration_seconds=cls._parse_duration_seconds(item),
            )
            if score > best_score:
                best_score = score
                best_vid = vid
        return best_vid, best_score

    @staticmethod
    def _build_search_queries(track: Track) -> list[tuple[str, str | None]]:
        clean_title = clean_track_title(track.title)
        primary_artist = track.artists[0] if track.artists else ""
        queries: list[tuple[str, str | None]] = []
        if primary_artist and clean_title:
            queries.append((f"{primary_artist} - {clean_title}", "songs"))
            queries.append((f"{primary_artist} {clean_title}", "songs"))
        if track.artist_name and track.title:
            queries.append((f"{track.artist_name} {track.title}", "songs"))
        if primary_artist and clean_title:
            queries.append((f"{primary_artist} - {clean_title}", None))
        if clean_title:
            queries.append((f"{clean_title} {primary_artist}".strip(), None))
        return queries

    def _search_by_isrc(self, track: Track) -> str | None:
        if not track.isrc or not self.ytmusic:
            return None
        try:
            results = self.ytmusic.search(query=track.isrc, filter="songs")
            vid, score = self._evaluate_search_results(results, track)
            if vid and score >= 0.65:
                logger.debug(
                    "Matched '%s' on YTMusic via verified ISRC (%s, score=%.2f).",
                    track.title,
                    track.isrc,
                    score,
                )
                return vid
        except Exception as err:
            logger.debug("YTMusic ISRC search failed for %s: %s", track.isrc, err)
        return None

    def _run_search_queries(self, track: Track) -> tuple[str | None, float]:
        assert self.ytmusic is not None
        best_vid: str | None = None
        best_score = 0.0
        for query_str, filter_type in self._build_search_queries(track):
            try:
                results = (
                    self.ytmusic.search(query=query_str, filter=filter_type)
                    if filter_type
                    else self.ytmusic.search(query=query_str)
                )
                vid, score = self._evaluate_search_results(results, track)
                if score > best_score:
                    best_score = score
                    best_vid = vid
                if best_score >= 0.80:
                    logger.debug("Matched '%s' on YTMusic via '%s' (score=%.2f).", track.title, query_str, score)
                    return best_vid, best_score
            except Exception as err:
                logger.debug("YTMusic query '%s' failed: %s", query_str, err)
        return best_vid, best_score

    def search_track(self, track: Track) -> str | None:
        """Search YouTube Music for a track and return its video ID."""
        if not self.ytmusic:
            return None

        isrc_match = self._search_by_isrc(track)
        if isrc_match:
            return isrc_match

        best_overall_vid, best_overall_score = self._run_search_queries(track)
        if best_overall_vid and best_overall_score >= 0.60:
            logger.debug("Matched '%s' on YTMusic with candidate score=%.2f.", track.title, best_overall_score)
            return best_overall_vid

        logger.warning(
            "Could not find a confident match for '%s' by %s on YouTube Music (best score: %.2f).",
            track.title,
            track.artist_name,
            best_overall_score,
        )
        return None

    # ------------------------------------------------------------------
    # Read operations (used when migrating YTMusic → Spotify)
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_single_track(item: dict, fallback_artists: list[str] | None = None) -> Track | None:
        """Convert a single raw YTMusic track dict into a Track model, or None if untitled."""
        title = item.get("title")
        if not title:
            return None
        artists_raw = item.get("artists") or []
        artists = [a.get("name", "") for a in artists_raw if a.get("name")]
        if not artists and fallback_artists is not None:
            artists = list(fallback_artists)
        album_info = item.get("album") or {}
        album = album_info.get("name", "Unknown Album") if isinstance(album_info, dict) else "Unknown Album"
        duration_seconds = item.get("duration_seconds") or 0
        return Track(
            title=title,
            artists=artists,
            album=album,
            duration_ms=int(duration_seconds) * 1000,
            video_id=item.get("videoId"),
        )

    @classmethod
    def _parse_playlist_tracks(cls, raw_tracks: list[dict], fallback_artists: list[str] | None = None) -> list[Track]:
        """Convert raw YTMusic playlist/liked-songs track dicts into Track models."""
        tracks: list[Track] = []
        for item in raw_tracks:
            parsed = cls._parse_single_track(item, fallback_artists=fallback_artists)
            if parsed is not None:
                tracks.append(parsed)
        return tracks

    def get_playlist(self, playlist_id: str) -> Playlist:
        """Fetch a YouTube Music playlist with all its tracks."""
        if not self.ytmusic:
            raise YTMusicAuthError("YTMusic client is not initialized. Run setup-auth first.")

        try:
            raw = self.ytmusic.get_playlist(playlistId=playlist_id, limit=None)
        except Exception as err:
            raise PlaylistFetchError(f"Failed to fetch YTMusic playlist '{playlist_id}': {err}") from err

        name = raw.get("title", "Migrated Playlist")
        description = raw.get("description", "") or "Migrated from YouTube Music"
        thumbnails = raw.get("thumbnails", [])
        cover_url = thumbnails[-1].get("url") if thumbnails else None
        tracks = self._parse_playlist_tracks(raw.get("tracks", []))

        logger.info("Loaded %d tracks from YTMusic playlist '%s'.", len(tracks), name)
        return Playlist(
            id=playlist_id,
            name=name,
            description=description,
            source="YouTube Music",
            tracks=tracks,
            cover_url=cover_url,
        )

    def get_liked_songs(self) -> Playlist:
        """Fetch the authenticated user's liked / favorite songs from YouTube Music."""
        if not self.ytmusic:
            raise YTMusicAuthError("YTMusic client is not initialized. Run setup-auth first.")

        try:
            raw = self.ytmusic.get_liked_songs(limit=None)
        except Exception as err:
            raise LikedSongsFetchError(f"Failed to fetch YouTube Music liked songs: {err}") from err

        name = raw.get("title", "Música que te gusta") or "Música que te gusta"
        description = raw.get("description", "") or "Liked Music from YouTube Music"
        thumbnails = raw.get("thumbnails", [])
        cover_url = thumbnails[-1].get("url") if thumbnails else None
        tracks = self._parse_playlist_tracks(raw.get("tracks", []), fallback_artists=["Unknown Artist"])

        logger.info("Loaded %d liked songs from YouTube Music.", len(tracks))
        return Playlist(
            id="LM",
            name=name,
            description=description,
            source="YouTube Music",
            tracks=tracks,
            cover_url=cover_url,
        )

    def get_existing_playlist(self, name: str) -> Playlist | None:
        """Find a user-owned YouTube Music playlist by name.

        Iterates through the authenticated user's playlists and returns
        the first exact (case-insensitive) name match, fully populated.

        Args:
            name: Playlist display name to search for.

        Returns:
            Fully populated :class:`Playlist`, or ``None`` if not found.
        """
        if not self.ytmusic:
            return None

        try:
            playlists = self.ytmusic.get_library_playlists(limit=None)
        except Exception as err:
            logger.warning("Could not list YTMusic library playlists: %s", err)
            return None

        for pl in playlists:
            if (pl.get("title") or "").strip().lower() == name.strip().lower():
                playlist_id = pl.get("playlistId")
                if playlist_id:
                    logger.info(
                        "Found existing YTMusic playlist '%s' (ID: %s).",
                        name,
                        playlist_id,
                    )
                    return self.get_playlist(playlist_id)

        return None

    def get_playlist_video_ids(self, playlist_id: str) -> set[str]:
        """Return the set of video IDs already in a YTMusic playlist.

        Used to detect duplicates before adding new tracks.

        Args:
            playlist_id: YouTube Music playlist ID.

        Returns:
            Set of video ID strings (empty if the playlist cannot be read).
        """
        try:
            raw = self.ytmusic.get_playlist(playlistId=playlist_id, limit=None)
            return {item["videoId"] for item in raw.get("tracks", []) if item.get("videoId")}
        except Exception as err:
            logger.warning(
                "Could not read existing tracks for playlist %s: %s",
                playlist_id,
                err,
            )
            return set()

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    def create_playlist(self, title: str, description: str = "") -> str:
        """Create a new YouTube Music playlist.

        Args:
            title:       Playlist display name.
            description: Optional description.

        Returns:
            New playlist ID string.

        Raises:
            RuntimeError: If the client is not authenticated or the API fails.
        """
        if not self.ytmusic:
            raise YTMusicAuthError("YTMusic client is not authenticated.")

        playlist_id = self.ytmusic.create_playlist(title=title, description=description)
        logger.info("Created YTMusic playlist '%s' (ID: %s).", title, playlist_id)
        return playlist_id

    def add_tracks(
        self,
        playlist_id: str,
        track_ids: list[str],
        chunk_size: int = 50,
    ) -> None:
        """Add video IDs to a YouTube Music playlist in safe-sized batches.

        Args:
            playlist_id: Target playlist ID.
            track_ids:   List of YouTube video IDs to add.
            chunk_size:  Batch size (ytmusicapi recommends ≤ 50 per call).

        Raises:
            YTMusicAuthError: If client is not authenticated.
            PlaylistModificationError: If a batch fails to be added.
        """
        if not self.ytmusic:
            raise YTMusicAuthError("YTMusic client is not authenticated.")

        for i in range(0, len(track_ids), chunk_size):
            chunk = track_ids[i : i + chunk_size]
            try:
                self.ytmusic.add_playlist_items(playlistId=playlist_id, videoIds=chunk)
                logger.info(
                    "Added batch of %d tracks to YTMusic playlist %s.",
                    len(chunk),
                    playlist_id,
                )
            except Exception as err:
                raise PlaylistModificationError(
                    f"Failed to add track batch to YTMusic playlist {playlist_id}: {err}"
                ) from err

    def clear_playlist(self, playlist_id: str) -> None:
        """Remove all tracks from a YouTube Music playlist.

        Args:
            playlist_id: Target playlist ID.

        Raises:
            YTMusicAuthError: If client is not authenticated.
            PlaylistModificationError: If clearing fails.
        """
        if not self.ytmusic:
            raise YTMusicAuthError("YTMusic client is not authenticated.")

        try:
            raw = self.ytmusic.get_playlist(playlistId=playlist_id, limit=None)
            tracks_to_remove = []
            for item in raw.get("tracks", []):
                if item.get("videoId") and item.get("setVideoId"):
                    tracks_to_remove.append({"videoId": item["videoId"], "setVideoId": item["setVideoId"]})

            # ytmusicapi allows removing all items by passing the list of dicts
            if tracks_to_remove:
                self.ytmusic.remove_playlist_items(playlist_id, tracks_to_remove)
                logger.info("Cleared %d tracks from YTMusic playlist %s.", len(tracks_to_remove), playlist_id)
            else:
                logger.info("YTMusic playlist %s is already empty.", playlist_id)
        except Exception as err:
            raise PlaylistModificationError(f"Failed to clear YTMusic playlist {playlist_id}: {err}") from err

    def add_liked_songs(self, track_ids: list[str]) -> None:
        """Add / rate songs as 'LIKE' (thumbs up) in the authenticated user's YouTube Music library.

        These tracks will directly appear in the system 'LM' (Música que te gusta) playlist.

        Args:
            track_ids: List of YouTube video IDs to rate as LIKE.

        Raises:
            YTMusicAuthError: If client is not authenticated.
            LikedSongsModifyError: If rating any track fails.
        """
        if not self.ytmusic:
            raise YTMusicAuthError("YTMusic client is not authenticated.")

        for video_id in track_ids:
            if not video_id:
                continue
            try:
                self.ytmusic.rate_song(videoId=video_id, rating="LIKE")
                logger.info("Rated video %s as LIKE in YouTube Music.", video_id)
            except Exception as err:
                raise LikedSongsModifyError(f"Failed to rate video {video_id} as LIKE: {err}") from err
