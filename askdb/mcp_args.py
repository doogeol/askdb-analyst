"""The words of `askdb mcp`, apart from the server so that the command line can name them cheaply."""
from __future__ import annotations

import argparse


def budget(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("1~100 사이의 정수") from None
    if not 1 <= value <= 100:
        raise argparse.ArgumentTypeError("1~100 사이의 정수")
    return value


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--trace", metavar="FILE", help=argparse.SUPPRESS)
    p.add_argument("--hello", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--warehouse", metavar="FILE", help=argparse.SUPPRESS)
    p.add_argument("--live", nargs="*", metavar="NAME", default=None, help=argparse.SUPPRESS)
    p.add_argument("--live-research", metavar="ID", help=argparse.SUPPRESS)  # a 딥리서치 sub-question
    p.add_argument("--live-pages", type=int, metavar="N", default=None, help=argparse.SUPPRESS)
    p.add_argument("--live-requests", type=int, metavar="N", default=None, help=argparse.SUPPRESS)
    p.add_argument("--plain", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--limits", metavar="K=S,...", default=None, help=argparse.SUPPRESS)  # waits.mcp_args
    p.add_argument("--ext", metavar="DIR", help=argparse.SUPPRESS)  # the question's external tools (ext_runtime)
    p.add_argument("--budget", type=budget, metavar="N", default=None, help=argparse.SUPPRESS)
