"""
migrator.py — Core orchestration for playlist-migrate bidirectional playlist migration.

This module provides :class:`PlaylistMigrator`, which coordinates the full
migration pipeline generically across any MusicProvider.
"""

from __future__ import annotations

import asyncio
import logging

from playlist_migrate.exceptions import InvalidConfigurationError, ProviderNotFoundError
from playlist_migrate.interfaces import MusicProvider
from playlist_migrate.models import (
    MigrationResult,
    Playlist,
    Track,
)
from playlist_migrate.utils import with_retries

logger = logging.getLogger(__name__)


class PlaylistMigrator:
    """Orchestrates playlist migration generically between any two providers.

    Args:
        providers: Dictionary mapping provider ID (e.g. 'spotify') to a MusicProvider instance.
    """

    def __init__(self, providers: dict[str, MusicProvider]) -> None:
        self.providers = providers

    # ------------------------------------------------------------------
    # Main migration flow
    # ------------------------------------------------------------------

    def _get_provider(self, provider_id: str, role: str) -> MusicProvider:
        provider = self.providers.get(provider_id)
        if not provider:
            raise ProviderNotFoundError(f"{role} provider '{provider_id}' not found.")
        return provider

    @staticmethod
    def _fetch_source(
        source_provider: MusicProvider,
        source_id: str,
        target_id: str,
        playlist_identifier: str | None,
        liked_songs: bool,
    ) -> tuple[Playlist, str]:
        if liked_songs:
            logger.info("Starting %s → %s Liked Songs migration", source_id, target_id)
            return source_provider.get_liked_songs(), f"{source_id.title()} → {target_id.title()} (Liked Songs)"
        if not playlist_identifier:
            raise InvalidConfigurationError("Either playlist_identifier or liked_songs=True must be provided.")
        logger.info("Starting %s → %s migration: %s", source_id, target_id, playlist_identifier)
        return source_provider.get_playlist(playlist_identifier), f"{source_id.title()} → {target_id.title()}"

    @staticmethod
    def _collect_existing_keys(
        existing_pl: Playlist | None, target_id: str
    ) -> tuple[set[str], set[str], set[str]]:
        existing_ids: set[str] = set()
        existing_isrcs: set[str] = set()
        existing_names: set[str] = set()
        if not existing_pl:
            return existing_ids, existing_isrcs, existing_names

        for t in existing_pl.tracks:
            native = t.spotify_id or t.video_id
            if native:
                if target_id == "spotify" and not native.startswith("spotify:track:"):
                    native = f"spotify:track:{native}"
                existing_ids.add(native)
            if t.isrc:
                existing_isrcs.add(t.isrc)
            existing_names.add(f"{t.artist_name} - {t.title}".lower())
        return existing_ids, existing_isrcs, existing_names

    @classmethod
    def _filter_new_tracks(
        cls,
        tracks: list[Track],
        track_ids: list[str],
        existing_pl: Playlist | None,
        target_id: str,
    ) -> tuple[list[str], int]:
        existing_ids, existing_isrcs, existing_names = cls._collect_existing_keys(existing_pl, target_id)
        new_ids: list[str] = []
        for track, tid in zip(tracks, track_ids, strict=False):
            name_key = f"{track.artist_name} - {track.title}".lower()
            is_duplicate = (
                not tid
                or tid in existing_ids
                or (track.isrc is not None and track.isrc in existing_isrcs)
                or name_key in existing_names
            )
            if is_duplicate:
                continue
            new_ids.append(tid)
            existing_ids.add(tid)
            if track.isrc:
                existing_isrcs.add(track.isrc)
            existing_names.add(name_key)

        total_found = sum(1 for u in track_ids if u)
        return new_ids, total_found - len(new_ids)

    @classmethod
    def _migrate_liked_songs(
        cls,
        target_provider: MusicProvider,
        target_id: str,
        source: Playlist,
        track_ids: list[str],
    ) -> tuple[str, int, int]:
        dest_playlist_id = "liked_songs" if target_id == "spotify" else "LM"
        try:
            existing_pl = target_provider.get_liked_songs()
        except Exception as err:
            logger.warning("Could not fetch target liked songs for duplicate detection: %s", err)
            existing_pl = None

        if existing_pl:
            print(f"    Checking existing {target_id.title()} Liked Songs for duplicates...")

        new_ids, skipped_count = cls._filter_new_tracks(source.tracks, track_ids, existing_pl, target_id)
        if skipped_count:
            print(f"⏩ Skipping {skipped_count} track(s) already liked.")
        if new_ids:
            print(f"❤️  Liking / Saving {len(new_ids)} track(s) in {target_id.title()} library...")
            target_provider.add_liked_songs(track_ids=new_ids)
        return dest_playlist_id, len(new_ids), skipped_count

    def _migrate_playlist(
        self,
        target_provider: MusicProvider,
        target_id: str,
        dest_name: str,
        source: Playlist,
        track_ids: list[str],
        sync: bool,
    ) -> tuple[str, int, int]:
        dest_playlist_id, existing_pl = self._resolve_playlist(target_provider, dest_name, source, target_id)
        if sync:
            print("\n🔄 Sync mode: Replacing target playlist contents to match exactly...")
            valid_ids = [tid for tid in track_ids if tid]
            target_provider.clear_playlist(dest_playlist_id)
            if valid_ids:
                target_provider.add_tracks(playlist_id=dest_playlist_id, track_ids=valid_ids)
            migrated_count, skipped_count = len(valid_ids), 0
        else:
            if existing_pl:
                print("    Adding missing tracks only.")
            new_ids, skipped_count = self._filter_new_tracks(source.tracks, track_ids, existing_pl, target_id)
            if skipped_count:
                print(f"⏩ Skipping {skipped_count} track(s) already in the playlist.")
            if new_ids:
                print(f"🚀 Adding {len(new_ids)} new track(s) to {target_id.title()}...")
                target_provider.add_tracks(playlist_id=dest_playlist_id, track_ids=new_ids)
            migrated_count = len(new_ids)

        self._upload_cover_if_supported(target_provider, target_id, dest_playlist_id, source.cover_url)
        return dest_playlist_id, migrated_count, skipped_count

    @staticmethod
    def _upload_cover_if_supported(
        target_provider: MusicProvider,
        target_id: str,
        dest_playlist_id: str,
        cover_url: str | None,
    ) -> None:
        if not cover_url:
            return
        if not hasattr(target_provider, "upload_cover_image"):
            print(f"⚠️  Note: {target_id.title()} does not support custom playlist cover uploads via API.")
            return
        print(f"🖼️  Uploading playlist cover image to {target_id.title()}...")
        try:
            target_provider.upload_cover_image(playlist_id=dest_playlist_id, image_url=cover_url)
        except Exception as err:
            logger.warning("Failed to upload cover: %s", err)

    async def migrate(
        self,
        source_id: str,
        target_id: str,
        playlist_identifier: str | None = None,
        target_name: str | None = None,
        sync: bool = False,
        liked_songs: bool = False,
    ) -> MigrationResult:
        """Migrate a playlist or liked songs library from a source provider to a target provider."""
        if not liked_songs and not playlist_identifier:
            raise InvalidConfigurationError("Either playlist_identifier or liked_songs=True must be provided.")

        source_provider = self._get_provider(source_id, "Source")
        target_provider = self._get_provider(target_id, "Target")
        source, direction_label = self._fetch_source(
            source_provider, source_id, target_id, playlist_identifier, liked_songs
        )
        dest_name = target_name or source.name

        if not source.tracks:
            logger.warning("%s playlist '%s' is empty. Aborting.", source_id.title(), source.name)
            return self._empty_result(dest_name, direction_label)

        print(f"\n🎵 Searching {target_id.title()} for {len(source.tracks)} tracks...")
        track_ids, failed = await self._search_tracks(target_provider, tracks=source.tracks)

        if liked_songs and target_name is None:
            dest_playlist_id, migrated_count, skipped_count = self._migrate_liked_songs(
                target_provider, target_id, source, track_ids
            )
        else:
            dest_playlist_id, migrated_count, skipped_count = self._migrate_playlist(
                target_provider, target_id, dest_name, source, track_ids, sync
            )

        result = MigrationResult(
            playlist_name=dest_name,
            target_playlist_id=dest_playlist_id,
            direction=direction_label,
            total_tracks=len(source.tracks),
            migrated_count=migrated_count,
            skipped_count=skipped_count,
            failed_tracks=failed,
        )
        self._print_summary(result)
        return result

    # ------------------------------------------------------------------
    # Internal helpers — search
    # ------------------------------------------------------------------

    @with_retries(max_retries=3, base_delay=1.0)
    async def _search_single(self, target_provider: MusicProvider, track: Track) -> str | None:
        return await asyncio.to_thread(target_provider.search_track, track)

    async def _search_tracks(
        self, target_provider: MusicProvider, tracks: list[Track]
    ) -> tuple[list[str], list[Track]]:
        total = len(tracks)
        tasks = [self._search_single(target_provider, track) for track in tracks]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        track_ids: list[str] = []
        failed: list[Track] = []

        for idx, (track, result) in enumerate(zip(tracks, results, strict=False), start=1):
            if isinstance(result, Exception):
                print(f"  [{idx}/{total}] ❌ Error searching for {track.display_name}: {result}")
                track_ids.append("")
                failed.append(track)
            elif result:
                print(f"  [{idx}/{total}] ✅ Found: {track.display_name}")
                track_ids.append(result)
            else:
                print(f"  [{idx}/{total}] ❌ Not found: {track.display_name}")
                track_ids.append("")
                failed.append(track)
        return track_ids, failed

    def _resolve_playlist(
        self, target_provider: MusicProvider, name: str, source: Playlist, target_id: str
    ) -> tuple[str, Playlist | None]:
        existing = target_provider.get_existing_playlist(name)
        if existing:
            print(f"\n📋 Playlist '{name}' already exists on {target_id.title()} (ID: {existing.id}).")
            return existing.id, existing

        print(f"\n🔨 Creating {target_id.title()} playlist: '{name}'...")
        playlist_id = target_provider.create_playlist(
            title=name,
            description=f"Migrated from {source.source} playlist: {source.name}. {source.description}",
        )
        return playlist_id, None

    @staticmethod
    def _empty_result(name: str, direction_label: str) -> MigrationResult:
        return MigrationResult(
            playlist_name=name,
            target_playlist_id="",
            direction=direction_label,
            total_tracks=0,
            migrated_count=0,
            skipped_count=0,
            failed_tracks=[],
        )

    @staticmethod
    def _print_summary(result: MigrationResult) -> None:
        print("\n✨ Migration Summary:")
        print(f"  • Direction:         {result.direction}")
        print(f"  • Playlist Name:     {result.playlist_name}")
        print(f"  • Destination ID:    {result.target_playlist_id}")
        print(f"  • Tracks Added:      {result.migrated_count} (skipped {result.skipped_count} duplicates)")
        print(
            f"  • Success Rate:      {result.success_rate:.1f}% ({result.migrated_count + result.skipped_count}/{result.total_tracks})"
        )
        if result.failed_tracks:
            print(f"  • Unmatched ({len(result.failed_tracks)}):")
            for ft in result.failed_tracks:
                print(f"    - {ft.display_name}")
