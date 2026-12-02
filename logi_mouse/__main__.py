import argparse
import sys


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="logi-mouse-control",
        description="Battery, DPI and scroll speed for Logitech mice.",
    )
    parser.add_argument("--info", action="store_true", help="print what the app can see, then exit")
    parser.add_argument("--scroll-daemon", action="store_true", help="run the scroll-speed service")
    args, rest = parser.parse_known_args()

    if args.info:
        from .cli import print_info

        return print_info()
    if args.scroll_daemon:
        from .scroll_daemon import run

        return run()
    from .app import main as gui

    return gui([sys.argv[0], *rest])


sys.exit(main())
