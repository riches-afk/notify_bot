"""Establish a real login terminal before entering the unmodified source CLI."""

import os

from relay_engine.cli_ctrl import main

if __name__ == '__main__':
    os.login_tty(0)
    raise SystemExit(main())
