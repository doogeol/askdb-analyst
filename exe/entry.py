"""Start script of the packaged executable (see askdb.spec)."""
import multiprocessing
import sys

from askdb import osdep

if __name__ == "__main__":
    multiprocessing.freeze_support()
    osdep.prepare_frozen()
    if len(sys.argv) == 1:  # double-click
        from askdb.desktop import main
    else:
        from askdb.cli import main
    main()
