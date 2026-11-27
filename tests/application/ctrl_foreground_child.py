import atexit
import sys

from relay_engine.cli import main


def finalizer() -> None:
    print('foreground finalizer entered', flush=True)
    assert sys.stdin.readline() == 'release\n'


if __name__ == '__main__':
    atexit.register(finalizer)
    raise SystemExit(main(sys.argv[1:]))
