import argparse
import logging
import sys

from . import config as configuration
from . import control


def dbus_command(method):
    from gi.repository import GLib

    from .service import call, error_text

    try:
        return call(method)[0]
    except GLib.Error as error:
        sys.exit(f"gmh: {error_text(error)}")


def enroll_in_terminal(face, name):
    """Inscannen zonder Systeeminstellingen: dezelfde sessie, alleen tekst."""
    import json
    import os
    import socket

    from gi.repository import GLib

    from .enroll import TICKS, unpack
    from .service import call, call_with_fd, error_text

    face_id = ""
    if face:
        faces = json.loads(call("ListFaces")[0])
        matches = [f for f in faces if face in (f["id"], f["name"])]
        if not matches:
            sys.exit(f"geen gezicht '{face}'. Bestaande: {', '.join(f['name'] for f in faces) or 'geen'}")
        face_id = matches[0]["id"]
    try:
        descriptor = call_with_fd("StartEnrollment", face_id, name or "", signature="(ss)")
    except GLib.Error as error:
        sys.exit(f"gmh: {error_text(error)}")
    stream = socket.socket(fileno=os.dup(descriptor))
    os.close(descriptor)
    print("Kijk naar de camera en beweeg je hoofd langzaam in een cirkel. Ctrl+C stopt.")
    last = None
    try:
        while True:
            packet = stream.recv(1 << 20)
            if not packet:
                sys.exit("de dienst heeft het inscannen beëindigd")
            meta, _jpeg = unpack(packet)
            if meta["phase"] in ("done", "error"):
                print()
                if meta["phase"] == "error":
                    sys.exit(meta["message"])
                print(f"Klaar: {meta['samples']} beelden opgeslagen.")
                return 0
            lit = meta["ticks"].count("1")
            line = f"\r[{'#' * (lit * 30 // TICKS):<30}] {meta['progress'] * 100:3.0f}%  {meta['hint']}"
            if line != last:
                print(f"{line:<90}", end="", flush=True)
                last = line
    except KeyboardInterrupt:
        print("\nAfgebroken.")
        return 1
    finally:
        stream.close()


def main():
    parser = argparse.ArgumentParser(prog="gmh", description="Lockt het scherm als je weg bent.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="start de dienst op de voorgrond")
    run.add_argument("--dry-run", action="store_true", help="alleen loggen, niet locken")
    enroll = commands.add_parser("enroll", help="gezicht inscannen in de terminal "
                                                "(normaal: Systeeminstellingen)")
    enroll.add_argument("--face", help="naam of id van een bestaand gezicht om te verbeteren")
    enroll.add_argument("--name", help="naam voor een nieuw gezicht")
    commands.add_parser("pause", help="pauzeer en geef de camera vrij")
    commands.add_parser("resume", help="hervat de controle")
    commands.add_parser("status", help="toon de huidige status")
    proto = commands.add_parser("prototype", help="testoverlay die vanzelf verdwijnt")
    proto.add_argument("--seconds", type=int, default=10, help="1-15, standaard 10")
    proto.add_argument("--style", choices=("blur", "opaque"), default="blur")
    proto.add_argument("--tint", type=float, help="donkere laag over de blur, 0-1 (standaard uit de config)")
    proto.add_argument("--no-inhibit", action="store_true", help="KWin-sneltoetsen niet blokkeren")
    proto_warning = commands.add_parser(
        "prototype-warning", help="de waarschuwingsrand laten aftellen, zonder te locken")
    proto_warning.add_argument("--seconds", type=int, default=5, help="1-60, standaard 5")
    commands.add_parser("overlay", help="intern: door de dienst gestart")
    commands.add_parser("after-stop", help="intern: lockt als een zachte lock is afgebroken")
    warning = commands.add_parser("warning", help="intern: waarschuwingsrand, door de dienst gestart")
    warning.add_argument("--soft", action="store_true", help="tekst voor de zachte lock (vervagen)")
    args = parser.parse_args()

    if args.command == "warning":
        # Zo licht mogelijk: geen configuratie, geen GLib, geen OpenCV.
        from .warning import main as warning_main

        return warning_main(args.soft)

    if args.command in ("pause", "resume"):
        print(dbus_command(args.command.capitalize()))
        return 0
    if args.command == "status":
        print(dbus_command("Describe"))
        return 0
    if args.command == "enroll":
        return enroll_in_terminal(args.face, args.name)

    if args.command == "after-stop":
        if control.SOFT_MARKER.exists():
            from .session import lock_session

            print("zachte lock afgebroken: scherm wordt echt gelockt", file=sys.stderr)
            lock_session()  # mislukt dit, dan blijft de marker staan
            control.SOFT_MARKER.unlink(missing_ok=True)
        return 0

    # journald voegt zelf een tijdstempel toe.
    fmt = "%(message)s" if not sys.stderr.isatty() else "%(asctime)s %(message)s"
    logging.basicConfig(level="INFO", format=fmt)
    config = configuration.load()
    logging.getLogger().setLevel(config.log_level.upper())

    if args.command == "prototype":
        from .overlay import run_prototype

        if args.tint is not None:
            if not 0 <= args.tint <= 1:
                parser.error("--tint moet tussen 0 en 1 liggen")
            config.overlay_tint = args.tint
        return run_prototype(config, args.seconds, args.style, not args.no_inhibit)
    if args.command == "prototype-warning":
        from .warning import run_prototype as run_warning_prototype

        return run_warning_prototype(args.seconds, config.soft_lock)
    if args.command == "overlay":
        from .overlay import OverlayProcess

        # Eigen maximum, los van de timer in de dienst.
        return OverlayProcess(config.overlay_style, config.overlay_tint, True,
                              config.soft_lock_timeout + 5, fade=config.overlay_fade).run()

    from .daemon import Daemon

    return Daemon(config, args.dry_run).run()


if __name__ == "__main__":
    sys.exit(main())
