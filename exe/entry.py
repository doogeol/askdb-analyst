"""Start script of the packaged executables (see askdb.spec): `askdb` with a console and, on Windows
and macOS, `askdb-app` without one (the desktop app)."""
import multiprocessing
import sys

from askdb import osdep


def app() -> None:
    """The windowed executable has no console: what would be printed goes to a file, and a start
    that fails says so in a message box."""
    from askdb import desktop_app

    desktop_app.main(sys.argv[1:])


if __name__ == "__main__":
    multiprocessing.freeze_support()
    osdep.prepare_frozen()
    if osdep.is_app_executable():
        app()
    else:
        if len(sys.argv) == 1:  # double-click
            from askdb.desktop import main
        elif sys.argv[1:2] == ["mcp"]:  # one per question: without the rest of the command line's imports
            from askdb.mcp_server import main as mcp_main

            mcp_main(sys.argv[2:])
            sys.exit(0)
        else:
            from askdb.cli import main
        main()
