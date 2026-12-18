"""Command line entry point.

``dj-digger <link>`` is all you need. The link can
be a playlist, an artist profile, someone's /likes or a single track, and there is
no subcommand to remember - ``dig`` is assumed when the first argument is not one.
The interactive crate browser is the desktop app (``dj-digger-gui``); this entry
point is headless: it digs, exports and opens links.
"""

import argparse
import getpass
import logging
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table

from . import __version__, links, soundcloud
from . import auth as auth_module
from . import browser as browser_module
from .automation_errors import AutomationError
from .config import LOG_LEVELS, AppConfig
from .diagnostics import log_safe_text
from .logging_setup import close_logging, configure_logging
from .models import Crate, LinkRecord
from .services import collection as dig_module
from .services.runtime import ApplicationServices
from .webext import link
from .webext import page as webpage

SUBCOMMANDS = {"dig", "open", "auth", "browser"}
HELP_FLAGS = {"-h", "--help", "-v", "--version"}

LOGGER = logging.getLogger("dj_digger")
SUMMARY_CSV_LIMIT = (
    "CSV export stopped. No CSV file was written or replaced. A CSV summary holds up to 8 MiB "
    "in the final file, 20,000 link rows and 4096 characters per original cell. To export a "
    "larger summary, run the command again with --export json and an output filename ending in .json."
)


def _add_shared_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"dj-digger {__version__}",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=LOG_LEVELS,
        help="Logging verbosity (default: INFO)",
    )
    parser.add_argument(
        "--log-file",
        metavar="PATH",
        help=(
            "Override daily local logs with this file (2 MiB with four backups)"
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dj-digger",
        description=(
            "Dig purchase and free-download links out of SoundCloud playlists, "
            "likes and profiles."
        ),
        epilog="Example: dj-digger https://soundcloud.com/someone/sets/a-playlist",
    )
    _add_shared_arguments(parser)

    subparsers = parser.add_subparsers(dest="command", required=True)
    _add_dig_command(subparsers)
    _add_open_command(subparsers)
    _add_auth_command(subparsers)
    _add_browser_command(subparsers)
    return parser


def _add_dig_command(subparsers) -> None:
    dig_cmd = subparsers.add_parser(
        "dig",
        help="Dig a SoundCloud link. Assumed by default.",
    )
    dig_cmd.add_argument(
        "target",
        nargs="?",
        help="SoundCloud URL (playlist, profile, /likes, track).",
    )
    dig_cmd.add_argument(
        "-f",
        "--format",
        "--export",
        dest="export_format",
        choices=links.EXPORT_FORMATS,
        default="json",
        help="Export format for the categorised links (default: json)",
    )
    dig_cmd.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Where to write the export. Defaults to soundcloud_links.<ext>",
    )
    dig_cmd.add_argument(
        "-n",
        "--limit",
        "--max-tracks",
        dest="limit",
        type=int,
        help="Process only the first N tracks",
    )
    dig_cmd.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        help="HTTP request timeout in seconds (default: 20)",
    )
    _add_shared_arguments(dig_cmd)


def _add_open_command(subparsers) -> None:
    open_cmd = subparsers.add_parser(
        "open",
        help="Reopen a previously exported summary.",
    )
    open_cmd.add_argument("summary_file", type=Path, help="Path to an exported JSON or CSV summary")
    open_cmd.add_argument(
        "--category",
        choices=links.CATEGORY_CHOICES,
        help="Open this category without being asked which one",
    )
    open_cmd.add_argument(
        "--skip",
        type=int,
        default=0,
        help="Number of links to skip before opening (default: 0)",
    )
    open_cmd.add_argument(
        "--limit",
        type=int,
        help="Maximum number of links to open",
    )
    open_cmd.add_argument(
        "--no-open",
        action="store_true",
        help="Only display the summary without opening anything",
    )
    _add_shared_arguments(open_cmd)


def _add_auth_command(subparsers) -> None:
    auth_cmd = subparsers.add_parser(
        "auth",
        help="Manage authentication for direct downloads.",
    )
    auth_sub = auth_cmd.add_subparsers(dest="auth_action")

    auth_login = auth_sub.add_parser("login", help="Log in to SoundCloud.")
    auth_login.add_argument(
        "--token",
        help="Paste an OAuth token directly instead of browser detection.",
    )

    auth_sub.add_parser("logout", help="Remove saved credentials.")
    auth_sub.add_parser("status", help="Show current authentication status.")

    _add_shared_arguments(auth_cmd)


def _add_browser_command(subparsers) -> None:
    browser_cmd = subparsers.add_parser(
        "browser",
        help="Connect or disconnect the dj-digger browser extension.",
    )
    browser_sub = browser_cmd.add_subparsers(dest="browser_action", required=True)
    browser_sub.add_parser(
        "register", help="Register the native messaging host and install the extension files."
    )
    browser_sub.add_parser(
        "unregister", help="Remove the native messaging host registration."
    )
    _add_shared_arguments(browser_cmd)


def inject_default_command(argv: Sequence[str]) -> list[str]:
    """Let ``dj-digger <link>`` mean ``dj-digger dig <link>``, and bare mean ``dig``."""

    tokens = list(argv)
    if set(tokens) & (set(SUBCOMMANDS) | set(HELP_FLAGS)):
        return tokens
    return ["dig", *tokens]


def parse_cli_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    raw = list(sys.argv[1:] if argv is None else argv)
    return build_parser().parse_args(inject_default_command(raw))


def _progress(console: Console) -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=True,
    )


def _dig_with_progress(
    target: str, options: dig_module.DigOptions, console: Console, service
) -> Crate:
    with _progress(console) as progress:
        task = progress.add_task(dig_module.STAGE_LINK, total=None)

        def on_progress(stage: str, done: int, total: int | None) -> None:
            progress.update(task, description=stage, completed=done, total=total)

        return service.read(target, options, progress=on_progress)


def _print_summary(
    console: Console,
    records: Sequence[LinkRecord],
    crate: Crate | None = None,
) -> None:
    counts = links.count_by_category(records)
    table = Table(title=crate.title if crate else None, title_justify="left")
    table.add_column("Store")
    table.add_column("Links", justify="right")
    # A dozen categories with most of them empty is noise, so only show the hits.
    for category in links.present_categories(records):
        table.add_row(category, str(counts[category]))
    table.add_section()
    table.add_row("total", str(len(records)))
    console.print(table)


def _dig_options(args: argparse.Namespace) -> dig_module.DigOptions:
    return dig_module.DigOptions(limit=args.limit, timeout=args.timeout)


def handle_dig(args: argparse.Namespace) -> int:
    with ApplicationServices() as services:
        return _handle_dig(args, services)


def _handle_dig(args, services) -> int:
    console = Console(stderr=True)
    options = _dig_options(args)

    if args.target is None:
        raise SystemExit(
            "Nothing to dig. Pass a SoundCloud link, or run dj-digger-gui to browse."
        )

    crate = _dig_with_progress(str(args.target), options, console, services.collection)

    if not crate.tracks:
        LOGGER.warning("No tracks found behind '%s'.", args.target)
        return 1

    if args.limit is not None:
        LOGGER.info("Collected %s tracks (limited to %s).", len(crate.tracks), args.limit)
    elif crate.declared_count and len(crate.tracks) != crate.declared_count:
        LOGGER.warning(
            "Collected %s tracks but the source declares %s.",
            len(crate.tracks),
            crate.declared_count,
        )
    else:
        LOGGER.info("Collected %s tracks.", len(crate.tracks))

    # The library is the source of truth, so a CLI dig joins it too.
    record = services.collection.persist(crate, None, args.export_format, args.output).record
    _print_summary(console, links.categorise_all(record.active_tracks), crate)
    return 0


def prompt_category_selection() -> str:
    prompt = (
        "Open which category? Enter one of: "
        + ", ".join(links.CATEGORY_CHOICES)
        + " (default: all): "
    )
    by_lower = {option.lower(): option for option in links.CATEGORY_CHOICES}
    while True:
        choice = input(prompt).strip().lower()
        if not choice:
            return "all"
        if choice in by_lower:
            return by_lower[choice]
        print("Please choose a valid category name.")


def _batch_open(args: argparse.Namespace, records: Sequence[LinkRecord]) -> None:
    category = args.category or prompt_category_selection()
    selected = [
        record for record in records if category == "all" or record.category == category
    ]
    if args.skip:
        selected = selected[max(0, args.skip) :]
    if args.limit is not None:
        selected = selected[: args.limit]

    if not selected:
        LOGGER.info("No links left to open for category '%s'.", category)
        return

    # The same setting the desktop opens links with.
    chosen = AppConfig().browser
    opened = browser_module.open_urls([record.link_url for record in selected], chosen)
    LOGGER.info("Opened %s links in browser '%s'.", opened, chosen or "the system default")


def handle_open(args: argparse.Namespace) -> int:
    console = Console(stderr=True)
    records = links.load_summary(Path(args.summary_file))
    _print_summary(console, records)
    if not args.no_open:
        _batch_open(args, records)
    return 0


def handle_browser(args: argparse.Namespace) -> int:
    from .webext import register

    console = Console()

    def show(text: str) -> None:
        console.print(text, markup=False, highlight=False)

    if args.browser_action == "unregister":
        removed = register.unregister()
        for item in removed:
            show(f"Removed {item}")
        show("Browser registration removed." if removed else "Nothing was registered.")
        return 0
    result = register.register()
    for item in result.written:
        show(f"Registered {item}")
    for note in result.notes:
        show(f"Note: {note}")
    show(f"Chrome, Edge, Brave: install the extension from {register.CHROME_STORE_URL}")
    show(f"Firefox, or a developer install (Load unpacked): {result.extension_dir}")
    return 0 if result.written else 1


def handle_auth(args: argparse.Namespace) -> int:
    console = Console()
    # No action given means status; argparse leaves auth_action as None then.
    action = args.auth_action or "status"
    if action == "login":
        return _auth_login(args, console)
    if action == "logout":
        auth_module.clear_token()
        if os.environ.get("SOUNDCLOUD_OAUTH_TOKEN", "").strip():
            console.print("Saved login removed. SOUNDCLOUD_OAUTH_TOKEN is still active.")
            return 0
        console.print("[green]Logged out. Saved SoundCloud credentials removed.[/green]")
        return 0
    return _auth_status(console)


def _auth_login(args: argparse.Namespace, console: Console) -> int:
    token = (args.token or "").strip()
    if token:
        return _login_with_token(token, console)
    return _login_interactively(console)


def _report_login(console: Console, username: str, user_id: int | None) -> int:
    console.print(
        f"[green]Logged in as [bold]{username}[/bold] "
        f"(ID: {user_id or 'N/A'}). Credentials saved securely.[/green]"
    )
    return 0


def _verify_and_report(token: str, client_id: str, console: Console) -> int:
    try:
        _, username, user_id = auth_module.verify_and_save(token, client_id)
    except auth_module.SoundCloudAuthError:
        console.print("[red]Verification failed. The provided OAuth token is invalid.[/red]")
        return 1
    return _report_login(console, username, user_id)


def _login_with_token(token: str, console: Console) -> int:
    env_token = os.environ.get("SOUNDCLOUD_OAUTH_TOKEN", "").strip()
    if env_token and env_token != token:
        console.print(
            "[red]SOUNDCLOUD_OAUTH_TOKEN overrides --token. Unset or "
            "update the environment variable first.[/red]"
        )
        return 1
    with soundcloud.SoundCloudClient(oauth_token=token) as client:
        return _verify_and_report(token, client.client_id, console)


def _login_interactively(console: Console) -> int:
    with soundcloud.SoundCloudClient() as client:
        stored_token = auth_module.get_stored_token()
        if stored_token:
            user_data = auth_module.verify_token(stored_token, client.client_id)
            if user_data:
                username = user_data.get("username") or "User"
                console.print(
                    f"[green]Already logged in as [bold]{username}[/bold].[/green]"
                )
                return 0
            if os.environ.get("SOUNDCLOUD_OAUTH_TOKEN", "").strip():
                console.print(
                    "[red]SOUNDCLOUD_OAUTH_TOKEN is invalid and overrides "
                    "saved logins. Unset or update it before logging in.[/red]"
                )
                return 1

        console.print("Scanning Firefox for an active SoundCloud session...")
        res = auth_module.auto_detect_and_verify(client.client_id)
        if res:
            _, username, user_id = res
            console.print(f"[green]Successfully detected session for [bold]{username}[/bold] (ID: {user_id or 'N/A'}). Credentials saved securely.[/green]")
            return 0

        if not sys.stdin.isatty():
            console.print(
                "[red]Interactive SoundCloud login needs a terminal; use "
                "--token TOKEN in scripts.[/red]"
            )
            return 1

        try:
            # InstanceLock (held by main) makes this process the only listener owner.
            with link.Listener() as listener:
                webpage.set_listener(listener)
                try:
                    _, username, user_id = auth_module.login_with_browser(
                        client.client_id,
                        status=lambda message: console.print(message),
                    )
                finally:
                    webpage.set_listener(None)
        except (auth_module.SoundCloudAuthError, AutomationError, OSError) as exc:  # no listener socket
            console.print(f"[yellow]{exc}[/yellow]")
            token = getpass.getpass(
                "Paste oauth_token instead (input is hidden; blank cancels): "
            ).strip()
            if not token:
                console.print("[yellow]SoundCloud login cancelled.[/yellow]")
                return 1
            return _verify_and_report(token, client.client_id, console)
        return _report_login(console, username, user_id)


def _auth_status(console: Console) -> int:
    environment_token = os.environ.get("SOUNDCLOUD_OAUTH_TOKEN", "").strip()
    info = {} if environment_token else auth_module.get_stored_auth_info()
    token = environment_token or info.get("oauth_token")
    if not token:
        console.print("[yellow]Authentication status: Not logged in.[/yellow]")
        return 0

    if environment_token:
        console.print("Using SOUNDCLOUD_OAUTH_TOKEN.")
    else:
        console.print(f"Stored user: [bold]{info.get('username') or 'Unknown'}[/bold]")
    with soundcloud.SoundCloudClient(oauth_token=token) as client:
        user_data = auth_module.verify_token(token, client.client_id)
        if user_data:
            console.print("[green]Token status: Valid & active.[/green]")
        else:
            console.print("[red]Token status: Expired or invalid.[/red]")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_cli_args(argv)

    lock = None
    started = None
    exit_status = 0
    failure = ""
    try:
        from .instance import InstanceLock
        from .paths import data_dir
        lock = InstanceLock(data_dir() / "instance.lock")
        args.log_file = configure_logging(args.log_level, args.log_file)
        started = time.monotonic()
        LOGGER.info("Command started: %s", args.command)
        handler = {"dig": handle_dig, "open": handle_open, "auth": handle_auth, "browser": handle_browser}
        exit_status = handler[args.command](args)
    except dig_module.TargetNotFound as exc:
        exit_status, failure = "SystemExit", type(exc).__name__
        raise SystemExit(log_safe_text(exc)) from exc
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        exit_status, failure = 2, type(exc).__name__
        LOGGER.exception("Command failed")
        text = SUMMARY_CSV_LIMIT if str(exc) == "summary_csv_limit" else log_safe_text(exc)
        Console(stderr=True).print(text, markup=False)
    except KeyboardInterrupt:
        exit_status, failure = 130, "KeyboardInterrupt"
        LOGGER.info("Interrupted.")
    except BaseException as exc:
        exit_status = type(exc).__name__
        raise
    finally:
        if lock is not None:
            try:
                if started is not None:
                    LOGGER.info("Command ended: %s exit=%s%s elapsed=%.3fs", args.command, exit_status,
                                f" type={failure}" if failure else "", time.monotonic() - started)
                close_logging()
            finally:
                lock.close()

    return exit_status
