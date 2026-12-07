"""Beslislogica zonder camera of systeemaanroepen (testbaar met een nepklok).

Alleen een bevestigde eigenaar zet de tellers terug. Daardoor lockt ook een
afwisseling van "geen gezicht" en "onbekend gezicht" uiteindelijk altijd.

"In beeld": je gezicht wordt niet herkend (weggedraaid, omlaag, of helemaal buiten
beeld), maar op jouw plek zit nog steeds iemand. Dat telt als aanwezig zolang het
een doorlopend spoor is vanaf je laatst herkende gezicht: elke controle iets op
(bijna) dezelfde plek, zonder gat van meer dan TRACK_GAP. Valt het spoor weg, dan
telt alleen een herkend gezicht weer.

Een onbekend gezicht lockt alleen snel als de waarneming zeker is (zie
vision.doubt): helemaal in beeld, scherp, recht vooruit, groot genoeg en een score
duidelijk onder de drempel. Een twijfelgeval telt op jouw plek (met spoor) als
"in beeld" en anders als "geen gezicht": dan loopt de gewone wachttijd.
"""

OWNER = "aanwezig"
IN_VIEW = "in beeld"
NO_FACE = "geen gezicht"
UNKNOWN = "onbekend gezicht"

UNKNOWN_GAP = 1.5  # langer geen onbekende dichtbij: opnieuw beginnen met tellen
# Op jouw plek is er ongeveer elke seconde een controle. Wie opzij leunt, is soms een
# paar controles niet te zien (bewogen, of net geen lichaam gevonden): 4 s overbrugt
# dat en blijft onder de standaardwachttijd (NoFaceLockAfter, 5 s).
TRACK_GAP = 4.0    # langer niets op jouw plek: het spoor is weg
# Hoofd of lichaam verschuift bij leunen of omdraaien al snel een flink stuk.
TRACK_REACH = 0.8  # zoveel keer de breedte/hoogte mag iets verschoven zijn
DOUBT_MARGIN = 0.1  # score zo dicht onder de drempel: twijfel, geen vreemde
EDGE_ZONE = 0.05   # deel van het beeld: zo dicht bij de rand "raakt" een kader de rand


def classify(config, result, box):
    """Met zachte lock tellen onbekenden op de achtergrond niet mee.

    Staat "meteen vergrendelen bij iemand anders" uit, dan telt een onbekend
    gezicht als "geen gezicht": vervagen/vergrendelen na de gewone wachttijd.
    """
    if result == UNKNOWN and not config.lock_on_unknown:
        return NO_FACE, None
    if config.soft_lock and result == UNKNOWN and box[2] < config.near_face_width:
        return NO_FACE, None
    return result, box


def touched_edges(box, size):
    """Welke randen van het detectiebeeld raakt dit kader (binnen EDGE_ZONE)?"""
    if box is None or size is None:
        return frozenset()
    x, y, w, h = box
    width, height = size
    edges = set()
    if x <= width * EDGE_ZONE:
        edges.add("links")
    if x + w >= width * (1 - EDGE_ZONE):
        edges.add("rechts")
    if y <= height * EDGE_ZONE:
        edges.add("boven")
    if y + h >= height * (1 - EDGE_ZONE):
        edges.add("onder")
    return frozenset(edges)


class SoftLock:
    """Toestand van een lopende zachte lock."""

    def __init__(self, config, now):
        self.config = config
        self.started = now
        self.hits = 0
        self.hit_at = None
        self.locking = False  # echte lock aangevraagd: niet meer terug

    def observe(self, result, now):
        """True als de overlay weg mag. Alleen met SFace gecontroleerde resultaten."""
        if self.locking:
            return False
        if result != OWNER:
            self.hits = 0
            self.hit_at = None
        elif self.hit_at is None or now - self.hit_at >= self.config.min_miss_spacing:
            self.hits += 1
            self.hit_at = now
        return self.hits >= self.config.soft_unlock_hits


class Policy:
    def __init__(self, config):
        self.config = config
        self.reset()

    def reset(self):
        self.confirmed = False  # was de vorige controle de eigenaar?
        self.box = None
        self.verified_at = 0.0
        self.absent_since = None
        self.misses = 0
        self.missed_at = None
        self.unknown_since = None
        self.anchor = None      # waar je het laatst gezien bent (gezicht of lichaam)
        self.seen_at = None     # wanneer
        self.owner_at = None    # laatste keer herkend
        self.edges = frozenset()  # randen van het beeld die het anker raakt

    def tracking(self, now):
        """Loopt er een spoor vanaf je herkende gezicht?"""
        if not self.config.stay_while_in_view or self.anchor is None or self.seen_at is None:
            return False
        if now - self.seen_at > TRACK_GAP:
            return False
        return now - self.owner_at < self.config.in_view_max_time

    def near(self, box):
        """Overlapt box met waar je het laatst was (met wat speling)?

        Raakte het anker een rand van het beeld, dan leun je daar waarschijnlijk uit
        beeld: naar die kant telt alles (je bent er nog, alleen niet te zien), en de
        speling in die richting rekent met de grootste maat van het anker, want het
        afgesneden kader is kleiner dan jij.
        """
        if self.anchor is None or box is None:
            return False
        ax, ay, aw, ah = self.anchor
        x, y, w, h = box
        rw = max(aw, ah) if self.edges & {"links", "rechts"} else aw
        rh = max(aw, ah) if self.edges & {"boven", "onder"} else ah
        inf = float("inf")
        left = -inf if "links" in self.edges else ax - rw * TRACK_REACH
        right = inf if "rechts" in self.edges else ax + aw + rw * TRACK_REACH
        top = -inf if "boven" in self.edges else ay - rh * TRACK_REACH
        bottom = inf if "onder" in self.edges else ay + ah + rh * TRACK_REACH
        return x < right and x + w > left and y < bottom and y + h > top

    def still_you(self, box, now):
        """Twijfelgeval (afgesneden, weggedraaid, onscherp, ...) op jouw plek, met spoor."""
        return self.tracking(now) and self.near(box)

    def _set_anchor(self, box, now, size):
        self.anchor, self.seen_at = box, now
        self.edges = touched_edges(box, size)

    def needs_recognition(self, box, now):
        """SFace alleen bij (her)verschijnen, verspringen, na een misser, of periodiek."""
        if not self.confirmed or self.box is None:
            return True
        if now - self.verified_at >= self.config.reverify_interval:
            return True
        return self._jumped(self.box, box)

    def _jumped(self, old, new):
        ox, oy, ow, oh = old
        nx, ny, nw, nh = new
        shift = max(abs((nx + nw / 2) - (ox + ow / 2)), abs((ny + nh / 2) - (oy + oh / 2)))
        scale = max(nw, ow) / max(min(nw, ow), 1)
        return shift > self.config.jump_distance * ow or scale > self.config.jump_scale

    def observe(self, result, box, now, verified, size=None):
        """Verwerk een waarneming. Geeft de lockreden terug, of None.

        size: (breedte, hoogte) van het detectiebeeld, voor de randen van het anker.
        """
        self.box = box
        if result == OWNER:
            if verified:
                self.verified_at = now
            self.confirmed = True
            self.absent_since = None
            self.misses = 0
            self.missed_at = None
            self.unknown_since = None
            self._set_anchor(box, now, size)
            self.owner_at = now
            return None

        self.confirmed = False
        if result == IN_VIEW:
            # Telt als aanwezig, maar zet een recente reeks onbekenden niet terug:
            # afwisselend "onbekend" en "in beeld" lockt dus nog steeds.
            self.absent_since = None
            self._set_anchor(box, now, size)
            if self.missed_at is not None and now - self.missed_at > UNKNOWN_GAP:
                self.misses = 0
                self.missed_at = None
                self.unknown_since = None
            return None
        if self.absent_since is None:
            self.absent_since = now
        if result == UNKNOWN:
            soft = self.config.soft_lock
            # Zachte lock: de ~2 s gelden voor iemand die in beeld blijft.
            if soft and self.missed_at is not None and now - self.missed_at > UNKNOWN_GAP:
                self.misses = 0
                self.unknown_since = None
            if self.unknown_since is None:
                self.unknown_since = now
            # Twee controles vlak na elkaar (bv. door nieuwe input) tellen als een.
            if self.missed_at is None or now - self.missed_at >= self.config.min_miss_spacing:
                self.misses += 1
                self.missed_at = now
            waited = not soft or now - self.unknown_since >= self.config.unknown_lock_after - 0.05
            if self.misses >= self.config.unknown_misses_to_lock and waited:
                return f"{self.misses}x alleen onbekend gezicht"
        elif now - self.absent_since >= self.config.no_face_lock_after - 0.05:
            return f"eigenaar {now - self.absent_since:.1f} s niet gezien, geen gezicht in beeld"
        return None

    def remaining(self, now):
        """Seconden tot de lock (of zachte lock) bij "geen gezicht", of None als die klok niet loopt."""
        if self.absent_since is None:
            return None
        return max(0.0, self.config.no_face_lock_after - (now - self.absent_since))

    def absent_for(self, now):
        """Hoe lang je al weg bent (0 als je er bent)."""
        return 0.0 if self.absent_since is None else now - self.absent_since

    def next_delay(self, result, now, idle):
        if result == OWNER:
            return self.config.idle_interval if idle else self.config.active_interval
        if result == IN_VIEW:
            return self.config.idle_interval  # vaak genoeg om het spoor vast te houden
        if result == UNKNOWN:
            if not self.config.soft_lock or self.unknown_since is None:
                return self.config.unknown_interval
            remaining = self.config.unknown_lock_after - (now - self.unknown_since)
            if remaining <= 0:
                return self.config.unknown_interval
            return max(self.config.min_miss_spacing, min(self.config.unknown_interval, remaining))
        remaining = self.config.no_face_lock_after - (now - self.absent_since)
        if remaining <= 0:
            return self.config.no_face_interval
        return max(0.1, min(self.config.no_face_interval, remaining))
