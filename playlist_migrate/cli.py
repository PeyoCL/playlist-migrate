"""
cli.py — Command-line interface for playlist-migrate.

Direct Migration:
    playlist-migrate "PLAYLIST_ID" --source spotify --target ytmusic
    playlist-migrate "PLxxxxxxxxxxxxxxxxxxxxxx" --source ytmusic --target spotify
    playlist-migrate --liked-songs-pl --source spotify --target ytmusic
    playlist-migrate -lsp -s spotify -t ytmusic --name "Mis Favoritas"

Authentication Setup:
    playlist-migrate setup-auth --from-file curl.txt
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv

from playlist_migrate.exceptions import (
    AuthError,
    InvalidConfigurationError,
    LikedSongsFetchError,
    NetworkError,
    PlaylistError,
    PlaylistMigrateError,
    RateLimitError,
)
from playlist_migrate.interfaces import MusicProvider
from playlist_migrate.migrator import PlaylistMigrator
from playlist_migrate.providers import SpotifyClient, YTMusicClient

logger = logging.getLogger(__name__)

BANNER = r"""
   ╭───►───╮   playlist-migrate
  │   ♫ ♪   │  https://github.com/PeyoCL/playlist-migrate
   ╰───◄───╯
"""


def _add_migration_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "playlist_id",
        nargs="?",
        metavar="PLAYLIST_ID",
        help="The native identifier (ID) of the source playlist (omitted if using --liked-songs-pl).",
    )
    p.add_argument(
        "--source",
        "-s",
        choices=["spotify", "ytmusic"],
        help="Source platform identifier.",
    )
    p.add_argument(
        "--target",
        "-t",
        choices=["spotify", "ytmusic"],
        help="Target platform identifier.",
    )
    p.add_argument(
        "--liked-songs-pl",
        "--liked-songs",
        "-lsp",
        action="store_true",
        dest="liked_songs",
        help="Migrate user's Liked Songs library ('Tus me gusta' / 'Liked Music') instead of a playlist ID.",
    )
    p.add_argument(
        "--name",
        "-n",
        metavar="NAME",
        default=None,
        help="Custom name for destination playlist (defaults to source playlist / library name).",
    )
    p.add_argument(
        "--auth-file",
        metavar="PATH",
        default="headers_auth.json",
        help="Path to YouTube Music headers auth JSON (default: headers_auth.json).",
    )
    p.add_argument(
        "--sync",
        action="store_true",
        help="Sync mode: Replaces destination playlist contents to match source exactly.",
    )
    p.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable verbose DEBUG logging.",
    )


def _build_parser() -> argparse.ArgumentParser:
    """Return the migration argument parser."""
    parser = argparse.ArgumentParser(
        prog="playlist-migrate",
        description="playlist-migrate: Extensible playlist migration between streaming services.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Commands & Examples:
  playlist-migrate <PLAYLIST_ID> --source <SRC> --target <TGT>     Migrate a playlist directly
  playlist-migrate --liked-songs-pl --source <SRC> --target <TGT>   Migrate Liked Songs ("Tus me gusta")
  playlist-migrate setup-auth [--from-file FILE]                   Generate YTMusic auth headers
""",
    )
    _add_migration_arguments(parser)
    return parser


def _build_setup_auth_parser() -> argparse.ArgumentParser:
    """Return the setup-auth argument parser."""
    parser = argparse.ArgumentParser(
        prog="playlist-migrate setup-auth",
        description="Converts browser-copied cURL headers into headers_auth.json for ytmusicapi.",
    )
    parser.add_argument(
        "--output",
        "-o",
        metavar="PATH",
        default="headers_auth.json",
        help="Output path for the auth JSON file (default: headers_auth.json).",
    )
    parser.add_argument(
        "--from-file",
        "-f",
        metavar="FILE",
        default=None,
        help="Path to text file containing raw HTTP headers or cURL command. If omitted, read from stdin.",
    )
    return parser


def _configure_logging(verbose: bool) -> None:
    """Configure root logger level and format."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


_MIGRATION_ERROR_MESSAGES: tuple[tuple[type[PlaylistMigrateError], str, str], ...] = (
    (RateLimitError, "Rate limit reached", "⏳ Rate Limit Exceeded"),
    (NetworkError, "Network error", "🌐 Network Error"),
    (LikedSongsFetchError, "Liked songs fetch error", "❤️ Liked Songs Error"),
    (PlaylistError, "Playlist operation failed", "📋 Playlist Error"),
    (InvalidConfigurationError, "Invalid configuration", "⚙️ Configuration Error"),
    (PlaylistMigrateError, "Migration domain error", "❌ Error"),
)


def _run_setup_auth(raw_args: list[str]) -> None:
    """Handle the ``setup-auth`` subcommand and exit."""
    parser = _build_setup_auth_parser()
    args = parser.parse_args(raw_args)
    _configure_logging(verbose=False)
    raw_text: str | None = None
    if args.from_file:
        input_path = Path(args.from_file)
        if not input_path.exists():
            print(f"❌ Error: File '{args.from_file}' not found.")
            sys.exit(1)
        raw_text = input_path.read_text(encoding="utf-8")

    try:
        YTMusicClient.setup_headers_auth(output_filepath=args.output, raw_input=raw_text)
    except AuthError as err:
        print(f"❌ Authentication setup failed: {err}")
        sys.exit(1)
    sys.exit(0)


def _init_providers(source: str, target: str, auth_file_path: str) -> dict[str, MusicProvider]:
    """Initialize only the music providers required for source and target."""
    providers: dict[str, MusicProvider] = {}
    platforms = (source, target)
    try:
        if "spotify" in platforms:
            providers["spotify"] = SpotifyClient()
        if "ytmusic" in platforms:
            if not Path(auth_file_path).exists():
                print(
                    f"⚠️  Auth file '{auth_file_path}' not found.\n"
                    "Run 'playlist-migrate setup-auth' first to authenticate "
                    "your YouTube Music account."
                )
                sys.exit(1)
            providers["ytmusic"] = YTMusicClient(auth_filepath=auth_file_path)
    except AuthError as err:
        logger.error("Authentication failed: %s", err)
        print(f"❌ Auth Error: {err}")
        sys.exit(1)
    return providers


def _handle_migration_error(err: Exception) -> None:
    """Log and print a user-facing message for a migration failure, then exit."""
    for exc_type, log_prefix, user_prefix in _MIGRATION_ERROR_MESSAGES:
        if isinstance(err, exc_type):
            logger.error("%s: %s", log_prefix, err)
            print(f"{user_prefix}: {err}")
            sys.exit(1)
    logger.error("Unexpected error during migration: %s", err)
    print(f"❌ Unexpected Error: {err}")
    sys.exit(1)


def _validate_migration_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Validate CLI arguments for a direct or liked-songs migration."""
    if not args.source or not args.target:
        parser.print_help()
        sys.exit(1)

    if not args.playlist_id and not args.liked_songs:
        print("❌ Error: Must specify a PLAYLIST_ID or use --liked-songs-pl (-lsp).")
        parser.print_help()
        sys.exit(1)

    if args.source == args.target:
        print("❌ Error: --source and --target cannot be the same platform.")
        sys.exit(1)


def main(args_list: list[str] | None = None) -> None:
    """CLI entry point — called by ``python -m playlist_migrate`` or ``playlist-migrate``."""
    print(BANNER)
    load_dotenv()
    raw_args = sys.argv[1:] if args_list is None else args_list

    if raw_args and raw_args[0] == "setup-auth":
        _run_setup_auth(raw_args[1:])
        return

    parser = _build_parser()
    args = parser.parse_args(raw_args)
    _validate_migration_args(parser, args)
    _configure_logging(verbose=args.verbose)

    providers = _init_providers(args.source, args.target, args.auth_file)
    migrator = PlaylistMigrator(providers)

    try:
        asyncio.run(
            migrator.migrate(
                source_id=args.source,
                target_id=args.target,
                playlist_identifier=args.playlist_id,
                target_name=args.name,
                sync=args.sync,
                liked_songs=args.liked_songs,
            )
        )
    except Exception as err:
        _handle_migration_error(err)


if __name__ == "__main__":
    main()
