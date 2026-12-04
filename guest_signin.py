"""Sign in to the WinLab guest at its sign-in screen by typing the lab credential over VNC.

2026-12-04.

    ~/.local/share/pipx/venvs/winlab/bin/python lab/mcstore/guest_signin.py [--settle SECONDS]

Run it with winlab's own Python: it uses winlab's VNC session and the credential file winlab
created for the guest (winlab.golden.CREDENTIAL). The lab guest stops at a sign-in screen
after every restart, and until someone signs in nothing typed by `winlab vnc run` reaches a
desktop, and winlab's own clock correction cannot be typed either.

The password is typed with winlab.vnc.type_text and is never printed, passed on a command line or
written to the action log: `winlab vnc type TEXT` would record TEXT in actions.jsonl, which is
why this does not use it. One line goes to the action log saying that a sign-in was typed.

Steps: Ctrl (lifts the lock screen if it is showing, and types nothing if the password box is
already there), wait, the password, Enter, wait --settle seconds for the desktop.

What it cannot do (rehearsed 2026-12-04): when the screen says "Your password has
expired and must be changed", the typed text is lost and Enter only opens the change-password
form. That was the real state of the lab guest after a restart. The fix is to clear the expiry
BEFORE the restart (ct.ps1 noexpire); the guest then signs itself in and this helper is not
needed. It is kept as the fallback for a plain sign-in screen, and it reports that it typed, not
that the sign-in worked: check with a guest report or `winlab vnc screenshot`.
Exit codes: 0 typed, 1 the lab refused (guest not running, another viewer attached), 3 winlab
is not importable (wrong Python), 4 no credential file.
"""

from __future__ import annotations

import argparse
import sys
import time

VERSION = "0.1.0"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="guest_signin.py", description=(__doc__ or "").split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("-v", "--version", action="version", version=VERSION)
    p.add_argument("--settle", type=float, default=25.0, help="seconds to wait after Enter (default 25)")
    a = p.parse_args(argv)
    if not 0 <= a.settle <= 600:
        print("guest_signin: --settle is 0 to 600 seconds", file=sys.stderr)
        return 2
    try:
        from winlab import core, golden, vnc
    except ImportError as e:
        print(f"guest_signin: winlab is not importable ({e}); run this with winlab's Python", file=sys.stderr)
        return 3
    if not golden.CREDENTIAL.exists():
        print(f"guest_signin: no credential file at {golden.CREDENTIAL}", file=sys.stderr)
        return 4
    password = golden.CREDENTIAL.read_text().strip()
    try:
        with vnc.session() as client:
            client.keyPress("ctrl")
            time.sleep(3)
            vnc.type_text(client, password, per_key_delay=0.05)
            time.sleep(0.5)
            client.keyPress("enter")
    except core.WinlabError as e:
        print(f"guest_signin: {e}", file=sys.stderr)
        return 1
    core.log_action("vnc-signin", "typed the lab credential at the sign-in screen (text not logged)", source="driver")
    time.sleep(a.settle)
    print(f"guest_signin {VERSION}: sign-in typed ({len(password)} characters, not shown); waited {a.settle:g} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
