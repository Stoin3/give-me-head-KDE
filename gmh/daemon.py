"""De achtergronddienst: een GLib-lus die slaapt tussen de controles."""

import logging
import signal
import subprocess
import time

import cv2
from gi.repository import Gio, GLib

from . import config as configuration
from . import control
from .enroll import EnrollmentSession
from .idle import IdleWatcher
from .policy import IN_VIEW, NO_FACE, OWNER, UNKNOWN, Policy, SoftLock, classify
from .service import Refused, Service
from .session import SCREENSAVER, lock_session, screen_is_locked
from .softlock import OverlayHandle, SystemWatcher
from .store import FaceStore, default_name
from .vision import Bodies, BodyCache, Camera, CameraError, Faces, doubt, sharpness, thumbnail
from .warning import WarningHandle

log = logging.getLogger("gmh")

DISABLED_EXIT_AFTER = 120  # uitgeschakeld en niemand bezig: dienst stopt (D-Bus start hem weer)
MIN_BODY_WIDTH = 40  # detectiepixels (320 breed): kleiner is iemand ver weg
STANDBY = ("gepauzeerd", "uitgeschakeld", "geen gezichten", "inscannen")

STATUS_TEXT = {
    "aanwezig": "Je wordt herkend",
    "in beeld": "Je bent in beeld (gezicht niet zichtbaar)",
    "geen gezicht": "Niemand in beeld",
    "onbekend gezicht": "Onbekend gezicht in beeld",
    "zachte lock": "Scherm vervaagd",
    "gelockt": "Scherm vergrendeld, camera uit",
    "gepauzeerd": "Gepauzeerd, camera uit",
    "camera niet beschikbaar": "Camera in gebruik door een andere app",
    "uitgeschakeld": "Uitgeschakeld",
    "geen gezichten": "Nog geen gezicht ingesteld",
    "inscannen": "Gezicht wordt ingescand",
}


class Daemon:
    def __init__(self, config, dry_run):
        self.config = config
        self.dry_run = dry_run
        self.loop = GLib.MainLoop()
        self.camera = Camera(config)
        self.faces = Faces(config)
        self.bodies = None        # pas geladen als het nodig is; False: model ontbreekt
        self.body_cache = BodyCache()  # laatste lichaam, hergebruikt als het beeld niet verandert
        self.store = FaceStore()
        self.policy = Policy(config)
        self.service = None
        self.enrollment = None
        self.idle_watcher = None
        self.idle_source = None
        self.exit_timer = None
        self.bus = None
        self.state = None
        self.idle = False
        self.locked = False
        self.paused = control.PAUSE_FLAG.exists()
        self.timer = None
        self.due = 0.0
        self.grace_until = 0.0
        self.would_have_locked = False
        self.exit_code = 0
        self.soft = None          # SoftLock zolang de zachte lock loopt
        self.overlay = None       # OverlayHandle (niet in dry-run)
        self.warning = None       # WarningHandle zolang de waarschuwingsrand staat
        self.watcher = None       # slaapstand, klep en sessiewissel
        self.soft_timer = None

    # --- hulpfuncties ---

    def set_state(self, state, reason=""):
        if state != self.state:
            log.info("status: %s -> %s%s", self.state or "start", state, f" ({reason})" if reason else "")
            self.state = state
            if self.service:
                self.service.status_changed()

    def status_text(self):
        text = STATUS_TEXT.get(self.state, "Actief")
        return f"{text} (proefmodus)" if self.dry_run else text

    @property
    def monitoring(self):
        """Wordt er nu gecontroleerd (of zou dat zo zijn, zonder lock)?"""
        return not (self.paused or self.locked or self.state in STANDBY)

    def schedule(self, delay):
        if self.timer is not None:
            GLib.source_remove(self.timer)
        self.due = time.monotonic() + delay
        self.timer = GLib.timeout_add(int(delay * 1000), self.on_timer)

    def cancel(self):
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None

    def suspend_checks(self, state, reason):
        self.stop_warning()
        self.cancel()
        self.camera.close()
        self.policy.reset()
        self.set_state(state, reason)

    # --- controle ---

    def on_timer(self):
        self.timer = None
        try:
            if self.locked:
                # Vangnet voor een gemist signaal, anders blijft de bewaking uit.
                self.set_locked(screen_is_locked(self.bus))
                if self.locked:
                    self.schedule(self.config.locked_poll)
            elif self.soft and self.soft.locking:
                self.request_lock()  # vorige poging is nog niet bevestigd
            elif self.monitoring:
                self.check()
        except Exception:
            log.exception("onverwachte fout; dienst stopt en wordt herstart")
            self.quit(1)
        return GLib.SOURCE_REMOVE

    def check(self):
        try:
            frame = self.camera.read()
        except CameraError as error:
            if self.soft:
                self.escalate(f"camera weggevallen: {error}")
                return
            # Bewust niet locken: bv. een videogesprek gebruikt de camera.
            self.stop_warning()
            self.policy.reset()
            self.set_state("camera niet beschikbaar", str(error))
            self.schedule(self.config.camera_retry)
            return

        face = self.faces.largest(frame)
        size = self.faces.size
        now = time.monotonic()
        box, score, verified, crop = None, None, False, None
        if face is None:
            result = NO_FACE
        else:
            box = face_box = tuple(float(v) for v in face[:4])
            if self.soft or self.policy.needs_recognition(box, now):
                verified = True
                crop = self.faces.crop(frame, face)
                score = self.faces.score(self.faces.embed(crop))
                result = OWNER if score >= self.config.match_threshold else UNKNOWN
            else:
                result = OWNER

        detail = "" if score is None else f"score {score:.3f}, {box[2]:.0f} px breed"
        if result == UNKNOWN:
            # Alleen een zekere waarneming telt als iemand anders (en lockt snel). Twijfel
            # (aan de rand, weggedraaid, onscherp, klein, net onder de drempel) is op
            # jouw plek met spoor "in beeld", en anders "geen gezicht": de gewone wachttijd.
            why = doubt(face, score, size, self.config, sharpness(crop))
            if why:
                detail += f", twijfel: {why}"
                if not self.soft and self.policy.still_you(box, now):
                    result = IN_VIEW
                else:
                    result, box = NO_FACE, None
        if face is not None and result != IN_VIEW:
            result, box = classify(self.config, result, box)
        # Geen (bruikbaar) gezicht: zit je lichaam nog op je plek? Niet als er op die
        # plek een onbekend gezicht recht vooruit kijkt: dan zit daar iemand anders.
        if (result == NO_FACE and not self.soft and self.policy.tracking(now)
                and (face is None or not self.policy.near(face_box))):
            body = self.find_body(frame, now)
            if body is not None:
                result, box = IN_VIEW, body
                detail = f"lichaam {body[2]:.0f} px breed"
        del frame
        log.debug("controle: %s %s%s", result, detail, " [idle]" if self.idle else "")
        reason = self.policy.observe(result, box, now, verified, size)
        if not self.soft:
            self.set_state(result, detail)

        if result == OWNER:
            self.would_have_locked = False

        if self.soft:
            if reason and result == UNKNOWN:
                self.escalate(f"{reason} tijdens zachte lock, {detail}")
                return
            if self.soft.observe(result, now):
                self.end_soft()
                log.info("%szachte lock opgeheven: eigenaar %dx herkend",
                         "DRY-RUN: " if self.dry_run else "", self.config.soft_unlock_hits)
        elif reason and now >= self.grace_until:
            if self.config.soft_lock and result == NO_FACE:
                if not (self.dry_run and self.would_have_locked):
                    if not self.start_soft(reason):
                        return
            elif self.dry_run:
                if not self.would_have_locked:
                    log.info("DRY-RUN: zou nu locken: %s %s", reason, detail)
                    self.would_have_locked = True
            else:
                self.lock(f"{reason} {detail}".strip())
                return

        self.update_warning(result, now)
        delay = self.policy.next_delay(result, time.monotonic(), self.idle)
        if self.soft and result == OWNER:
            delay = self.config.no_face_interval  # snel de tweede herkenning doen
        self.schedule(delay)

    # --- waarschuwingsrand ---

    def update_warning(self, result, now):
        """Na elke controle: rand met aftelklok tonen, bijwerken of weghalen.

        Alleen bij de "geen gezicht"-klok (niet bij een onbekend gezicht, niet tijdens
        een zachte lock) en alleen als WarningBorder aanstaat. Ook in dry-run.
        """
        remaining = self.warning_remaining(result, now)
        if remaining is None:
            self.stop_warning()
            return
        soft = self.config.soft_lock
        if self.warning is not None and self.warning.soft != soft:
            self.stop_warning()  # andere tekst ("vervaagt" of "vergrendelt")
        if self.warning is None:
            self.warning = WarningHandle(soft)
        self.warning.show(remaining, now)  # problemen komen alleen in de log

    def warning_remaining(self, result, now):
        """Seconden tot de lock of zachte lock als de rand moet staan, anders None."""
        config = self.config
        if (not config.warning_border or result != NO_FACE or self.soft
                or self.locked or self.paused or (self.dry_run and self.would_have_locked)):
            return None
        remaining = self.policy.remaining(now)
        if remaining is None or self.policy.absent_for(now) < config.warning_delay:
            return None
        # Vlak na ontgrendelen wacht de lock op het einde van de gratieperiode.
        return max(remaining, self.grace_until - now)

    def stop_warning(self):
        """Rand weg (lock, zachte lock, pauze, stop)."""
        if self.warning is not None:
            handle, self.warning = self.warning, None
            handle.close()

    def find_body(self, frame, now):
        """Een lichaam op de plek waar je het laatst was, of None.

        Alleen aangeroepen zolang het spoor loopt. Is het beeld sinds de vorige vondst
        (binnen hetzelfde spoor, kort geleden) nauwelijks veranderd, dan geldt die nog.
        """
        thumb = thumbnail(frame)
        track = (self.policy, self.policy.owner_at)
        body = self.body_cache.get(thumb, now, track)
        if body is not None and self.policy.near(body):
            log.debug("lichaam: beeld nauwelijks veranderd, vorige vondst hergebruikt")
            return body
        self.body_cache.clear()
        if self.bodies is None:
            try:
                self.bodies = Bodies()
            except (FileNotFoundError, cv2.error) as error:
                log.warning("lichaamsdetectie niet beschikbaar: %s", error)
                self.bodies = False
        if not self.bodies:
            return None
        for body in self.bodies.detect(frame):
            if body[2] >= MIN_BODY_WIDTH and self.policy.near(body):
                self.body_cache.put(thumb, body, now, track)
                return body
        return None

    def lock(self, reason):
        self.stop_warning()
        log.info("LOCK: %s", reason)
        self.request_lock()

    def request_lock(self):
        try:
            lock_session()
        except (OSError, subprocess.SubprocessError, RuntimeError) as error:
            log.error("locken mislukt: %s", error)
        # Het ActiveChanged-signaal zet de camera uit. Komt dat niet, dan
        # controleren we opnieuw en proberen we weer te locken.
        self.schedule(self.config.lock_retry)

    # --- zachte lock ---

    def start_soft(self, reason):
        """False als in plaats daarvan echt gelockt wordt."""
        if self.dry_run:
            log.info("DRY-RUN: zou nu de zachte lock tonen: %s", reason)
        else:
            if self.watcher is None or not self.watcher.ok:
                self.lock(f"{reason}; geen zachte lock, slaapstand/klep niet te bewaken")
                return False
            self.stop_warning()
            log.info("zachte lock: %s", reason)
            try:
                control.SOFT_MARKER.touch(mode=0o600)
                self.overlay = OverlayHandle(self.on_overlay_failed)
            except OSError as error:
                control.SOFT_MARKER.unlink(missing_ok=True)
                self.lock(f"overlay niet te starten: {error}")
                return False
        self.soft = SoftLock(self.config, time.monotonic())
        self.soft_timer = GLib.timeout_add(int(self.config.soft_lock_timeout * 1000),
                                           self.on_soft_timeout)
        self.set_state("zachte lock")
        return True

    def on_soft_timeout(self):
        self.soft_timer = None
        self.escalate(f"eigenaar niet terug binnen {self.config.soft_lock_timeout:.0f} s")
        return GLib.SOURCE_REMOVE

    def on_overlay_failed(self, reason):
        if self.soft:
            self.escalate(f"overlay: {reason}")

    def escalate(self, reason):
        """Van zachte lock naar echte lock. De overlay blijft staan tot die er is."""
        if not self.soft or self.soft.locking:
            return
        if self.dry_run:
            log.info("DRY-RUN: zou nu echt locken: %s", reason)
            self.would_have_locked = True
            self.end_soft()
            self.policy.reset()
            self.schedule(self.config.lock_retry)
            return
        self.soft.locking = True
        self.lock(reason)

    def end_soft(self):
        if self.soft_timer is not None:
            GLib.source_remove(self.soft_timer)
            self.soft_timer = None
        if self.overlay:
            self.overlay.close()
            self.overlay = None
        if self.soft and not self.dry_run:
            control.SOFT_MARKER.unlink(missing_ok=True)
        self.soft = None

    def on_system_event(self, reason):
        """Slaapstand, klep dicht of sessiewissel. True als er gelockt wordt."""
        if self.locked or (self.paused and not self.soft):
            return False
        if reason == "andere sessie actief" and not self.soft:
            return False
        if self.dry_run:
            if self.soft:
                self.escalate(reason)
            else:
                log.info("DRY-RUN: zou nu locken: %s", reason)
            return False
        if self.soft:
            self.escalate(reason)
        else:
            self.lock(reason)
        return True

    # --- gebeurtenissen ---

    def on_idle(self, idle):
        self.idle = idle
        log.debug("invoer: %s", "idle" if idle else "actief")
        if not self.monitoring or self.state == "camera niet beschikbaar":
            return
        if not idle:
            self.schedule(0)  # input na een pauze: meteen controleren
        elif self.timer is not None and self.due - time.monotonic() > self.config.idle_interval:
            # De idle-drempel is net verstreken: niet op het lange interval wachten.
            self.schedule(0)

    def on_wayland(self, *_):
        try:
            self.idle_watcher.dispatch()
        except (OSError, ConnectionError) as error:
            log.error("%s", error)
            self.quit(1)
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def on_screensaver(self, _bus, _sender, _path, _iface, _signal, parameters):
        self.set_locked(parameters.unpack()[0])

    def set_locked(self, locked):
        if locked == self.locked:
            return
        self.locked = locked
        if locked:
            self.end_soft()  # het echte lockscherm staat ervoor
            if not self.dry_run:
                # Ook een marker van een eerdere, afgebroken zachte lock is nu afgehandeld.
                control.SOFT_MARKER.unlink(missing_ok=True)
            if self.enrollment:
                self.enrollment.cancel("scherm vergrendeld")
            if self.watcher:
                self.watcher.screen_locked()
            self.suspend_checks("gelockt", "camera uit")
            self.schedule(self.config.locked_poll)
        else:
            log.info("scherm ontgrendeld")
            self.resume_checks()

    def resume_checks(self):
        self.policy.reset()
        self.would_have_locked = False
        self.update_exit_timer()
        if self.paused:
            self.suspend_checks("gepauzeerd", "camera uit")
            return
        if self.enrollment:
            self.suspend_checks("inscannen", "camera voor het inscannen")
            return
        if not self.config.enabled:
            self.suspend_checks("uitgeschakeld", "camera uit")
            return
        if not len(self.faces.references) and not self.dry_run:
            self.suspend_checks("geen gezichten", "eerst een gezicht toevoegen")
            return
        self.grace_until = time.monotonic() + self.config.unlock_grace
        self.set_state("hervat")
        self.schedule(0)

    def refuse_during_soft(self, command):
        """Tijdens een zachte lock zou dit een omweg zijn: weigeren en echt locken."""
        if self.soft:
            self.escalate(f"'{command}' tijdens zachte lock")
            raise Refused(f"geweigerd: zachte lock actief, '{command}' lockt het scherm echt")

    def run_command(self, command):
        if self.soft and command in ("pause", "reload"):
            # Anders zou dit een manier zijn om de zachte lock te omzeilen.
            self.escalate(f"'{command}' tijdens zachte lock")
            return f"geweigerd: zachte lock actief, '{command}' lockt het scherm echt"
        if command == "pause":
            control.PAUSE_FLAG.touch(mode=0o600)
            self.paused = True
            if not self.locked and not self.enrollment:
                self.suspend_checks("gepauzeerd", "op verzoek, camera uit")
            elif self.service:
                self.service.status_changed()
            return "gepauzeerd, camera vrijgegeven"
        if command == "resume":
            control.PAUSE_FLAG.unlink(missing_ok=True)
            if self.paused:
                self.paused = False
                if not self.locked:
                    self.resume_checks()
                elif self.service:
                    self.service.status_changed()
            return "hervat"
        if command == "status":
            mode = " (dry-run)" if self.dry_run else ""
            soft = "ja" if self.soft else "nee"
            faces = ", ".join(f"{f.name} ({len(f.samples)})" for f in self.store.faces()) or "geen"
            return (f"status: {self.state}{mode}\n"
                    f"ingeschakeld: {'ja' if self.config.enabled else 'nee'}\n"
                    f"zachte lock actief: {soft}\n"
                    f"gepauzeerd: {'ja' if self.paused else 'nee'}\n"
                    f"camera open: {'ja' if self.camera.is_open or self.enrollment else 'nee'}\n"
                    f"gezichten: {faces}\n"
                    f"referentiebeelden: {len(self.faces.references)}")
        if command == "reload":
            count = self.faces.load_references(self.store)
            self.policy.reset()
            log.info("%d referentiebeelden herladen", count)
            if not self.locked and not self.soft:
                self.resume_checks()
            return f"{count} referentiebeelden geladen"
        return f"onbekend commando: {command}"

    def reconfigure(self):
        """~/.config/gmhrc opnieuw lezen (na Toepassen in Systeeminstellingen)."""
        self.refuse_during_soft("reconfigure")
        self.stop_warning()
        old, new = self.config, configuration.load()
        self.config = new
        logging.getLogger().setLevel(new.log_level.upper())
        self.faces.set_config(new)
        self.cancel()
        self.camera.close()
        self.camera = Camera(new)
        self.policy = Policy(new)
        if self.idle_watcher is not None and new.idle_after != old.idle_after:
            self.start_idle_watcher()
        if new.soft_lock and self.watcher is None:
            self.watcher = SystemWatcher(self.on_system_event)
        log.info("configuratie opnieuw geladen")
        if self.locked:
            self.schedule(self.config.locked_poll)
        else:
            self.resume_checks()
        if self.service:
            self.service.status_changed()

    def remove_face(self, face_id):
        self.refuse_during_soft("gezicht verwijderen")
        name = self.store.get(face_id).name
        self.store.remove(face_id)
        count = self.faces.load_references(self.store)
        log.info("gezicht '%s' verwijderd, %d referentiebeelden over", name, count)
        if self.service:
            self.service.faces_changed()
        if not self.locked and not self.enrollment:
            self.resume_checks()

    # --- inscannen ---

    def start_enrollment(self, face_id, name):
        """Geeft de fd van de preview-socket terug (voor de aanvrager)."""
        self.refuse_during_soft("inscannen")
        if self.locked:
            raise Refused("geweigerd: het scherm is vergrendeld")
        if self.enrollment:
            self.enrollment.cancel("nieuwe inscansessie")
        self.store.ensure()
        session = EnrollmentSession(self.config, Camera(self.config), self.faces, self.store,
                                    face_id, name or default_name(), self.on_enrollment_end)
        descriptor = session.client_fd()
        self.enrollment = session
        self.suspend_checks("inscannen", "camera voor het inscannen")
        self.update_exit_timer()
        session.start()
        return descriptor

    def finish_enrollment(self):
        if self.enrollment:
            self.enrollment.request_finish()

    def cancel_enrollment(self):
        if self.enrollment:
            self.enrollment.cancel("op verzoek")

    def on_enrollment_end(self, face_id):
        self.enrollment = None
        if face_id:
            count = self.faces.load_references(self.store)
            log.info("%d referentiebeelden geladen", count)
            if self.service:
                self.service.faces_changed()
        if not self.locked:
            self.resume_checks()
        else:
            self.update_exit_timer()

    def update_exit_timer(self):
        """Uitgeschakeld: na een tijdje stoppen. De module start de dienst zo nodig weer."""
        idle = (not self.config.enabled and self.enrollment is None and not self.soft
                and not self.dry_run and self.service is not None)
        if idle and self.exit_timer is None:
            self.exit_timer = GLib.timeout_add_seconds(DISABLED_EXIT_AFTER, self.on_exit_timer)
        elif not idle and self.exit_timer is not None:
            GLib.source_remove(self.exit_timer)
            self.exit_timer = None

    def on_exit_timer(self):
        self.exit_timer = None
        log.info("uitgeschakeld: dienst stopt tot hij weer nodig is")
        self.quit(0)
        return GLib.SOURCE_REMOVE

    def start_idle_watcher(self):
        if self.idle_source is not None:
            GLib.source_remove(self.idle_source)
            self.idle_source = None
        if self.idle_watcher is not None:
            self.idle_watcher.close()
        self.idle_watcher = IdleWatcher(int(self.config.idle_after * 1000), self.on_idle)
        if not self.idle_watcher.ignores_inhibitors:
            log.warning("oude idle-notifier: een video kan 'idle' tegenhouden")
        self.idle_source = GLib.io_add_watch(self.idle_watcher.fileno(), GLib.PRIORITY_DEFAULT,
                                             GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, self.on_wayland)

    # --- levensloop ---

    def quit(self, code=0):
        self.exit_code = code
        self.loop.quit()

    def on_stop(self):
        self.quit(0)
        return GLib.SOURCE_REMOVE

    def lock_before_exit(self):
        """De dienst stopt tijdens een zachte lock. De marker blijft bij twijfel staan,
        zodat ExecStopPost of de volgende start alsnog lockt."""
        log.info("LOCK: dienst stopt tijdens zachte lock")
        try:
            lock_session()
        except (OSError, subprocess.SubprocessError, RuntimeError) as error:
            log.error("locken mislukt: %s", error)
            return
        for _ in range(20):
            if screen_is_locked(self.bus):
                control.SOFT_MARKER.unlink(missing_ok=True)
                return
            time.sleep(0.1)

    def run(self):
        count = self.faces.load_references(self.store)
        if count == 0:
            log.warning("nog geen gezicht ingesteld: voeg er een toe in Systeeminstellingen")

        self.service = Service(self)
        self.service.start()
        try:
            for number in (signal.SIGINT, signal.SIGTERM):
                GLib.unix_signal_add(GLib.PRIORITY_HIGH, number, self.on_stop)

            self.start_idle_watcher()
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
            self.bus.signal_subscribe(None, SCREENSAVER, "ActiveChanged", None, None,
                                      Gio.DBusSignalFlags.NONE, self.on_screensaver)
            log.info("gestart%s, %d referentiebeelden%s", " in DRY-RUN" if self.dry_run else "",
                     count, "" if self.config.enabled else ", uitgeschakeld")
            if self.config.soft_lock:
                self.watcher = SystemWatcher(self.on_system_event)
            if screen_is_locked(self.bus):
                self.set_locked(True)
                control.SOFT_MARKER.unlink(missing_ok=True)
            elif control.SOFT_MARKER.exists() and not self.dry_run:
                self.resume_checks()
                self.lock("een eerdere zachte lock is niet afgerond")
            else:
                self.resume_checks()
            self.loop.run()
        finally:
            if self.enrollment:
                self.enrollment.cancel("dienst stopt")
            self.stop_warning()
            if self.soft and not self.dry_run:
                self.lock_before_exit()
            self.camera.close()
            self.service.stop()
            log.info("gestopt")
        return self.exit_code
