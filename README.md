# Give me Head (GMH) voor KDE Plasma

Vergrendelt het scherm als je wegloopt, op basis van je gezicht. Fedora, KDE Plasma 6 (Wayland), alleen CPU.

Voorheen *FaceID* (`facelock`). Je gezichten en instellingen worden bij de eerste start overgenomen.
Instellen gaat in **Systeeminstellingen › Beveiliging & privacy › Give me Head**.

## Installeren

```
./install.sh              # alles in je thuismap, geen sudo
./install.sh --system     # de pagina in Systeeminstellingen in /usr (sudo), meteen zichtbaar
```

Zonder `--system` verschijnt de pagina pas na één keer uit- en inloggen. Het script bouwt de
module met je eigen compiler als de KDE-ontwikkelpakketten er zijn, en anders in een
Fedora-container (podman). Je systeem blijft dan schoon.

Daarna: open de pagina en kies **Gezicht toevoegen**. Kijk in de camera en beweeg je hoofd
langzaam in een cirkel tot de ring vol is. Zolang er geen gezicht is ingesteld, lockt er niets.

Je kunt de pagina ook direct openen: `systemsettings kcm_gmh`, of met
`systemsettings kcm_gmh --args add` meteen op "Gezicht toevoegen". De pagina is ook te
vinden via KRunner en het startmenu ("gezicht", "face id", "camera vergrendelen").

## Wat je kunt instellen

| Instelling | Betekenis |
|---|---|
| Hoofdschakelaar | Aan/uit. Uit: de dienst stopt na 2 minuten en de camera blijft dicht. |
| Pauzeren | Camera vrijgeven, bijvoorbeeld voor een videogesprek. Blijft zo tot je hervat of herstart. |
| Gezichten | Meerdere gezichten. **Verbeteren** voegt een scan toe (met bril, ander licht). |
| Na | Seconden zonder gezicht voordat er iets gebeurt (1-60). |
| Ontgrendeld blijven zolang je in beeld bent | Wegkijken, omlaag kijken of opzij leunen telt niet als weg (zie hieronder). Standaard aan. |
| Dan | Meteen vergrendelen, of eerst vervagen (zachte lock) en daarna vergrendelen. |
| Vergrendelen na | Hoe lang het scherm vervaagd blijft voordat het echt vergrendelt (5-600 s). |
| Vervaging, donkerte, vervaagduur | Wazig of helemaal donker, hoe donker, en hoe lang de vervaag-animatie duurt. |
| Onbekend gezicht | Meteen vergrendelen als iemand anders voor het scherm zit. Uit: telt als "weg". |
| Strengheid | Herkenningsdrempel. Rechts: moeilijker voor anderen, maar vaker onterecht niet herkend. |
| Camera | Welke camera. |

Toepassen, Standaardwaarden en Herstellen werken zoals op elke andere pagina. De
instellingen staan in `~/.config/gmhrc` (KDE-formaat). Alle opties, ook die niet op de
pagina staan (intervallen, logniveau), staan met hun grenzen in `data/gmh.kcfg`.
Een oude `~/.config/facelock/config.toml` wordt bij de eerste start eenmalig overgenomen.

## Herkenning

Detectie met YuNet, herkenning met MobileFaceNet (ArcFace, getraind op WebFace600K). Het
beeld wordt in 640×480 gelezen. De detectie draait op een verkleining naar 320 breed; het
gezicht wordt uit het volle beeld gesneden, zodat de herkenner een scherpere uitsnede krijgt.

Vergeleken met de vorige versie (SFace op 320×240), gemeten op deze laptop:

| | Oud | Nieuw |
|---|---|---|
| LFW-nauwkeurigheid (6000 paren) | 99,37 % | **99,55 %** |
| Herkend bij 0,1 % vals-positief | 98,47 % | **99,13 %** |
| Hoogste score van een vreemde (LFW) | 0,404 | **0,331** |
| CPU per controle met herkenning | 113 ms | **68 ms** |
| Geheugen voor het model | 109 MB | **22 MB** |

Bij het inscannen worden ongeveer 20 opnamen gemaakt, verdeeld over recht vooruit en acht
richtingen. Onscherpe opnamen (bewogen) worden overgeslagen en opnamen die niet op de rest
lijken (verkeerde detectie) weggelaten.

Licentie: het herkenningsmodel komt van InsightFace en mag alleen niet-commercieel worden
gebruikt.

## In de terminal

| Commando | Wat het doet |
|---|---|
| `gmh status` | huidige status |
| `gmh pause` / `gmh resume` | pauzeren / hervatten |
| `gmh enroll` | gezicht inscannen zonder Systeeminstellingen |
| `gmh enroll --face "Naam"` | een bestaand gezicht verbeteren |
| `gmh run --dry-run` | op de voorgrond, alleen loggen (stop eerst de dienst) |
| `gmh prototype` | de vervaging 10 s laten zien, zonder echt te locken |
| `journalctl --user -u gmh -f` | live log |

De dienst heet `gmh.service` (systemd, gebruiker) en is via D-Bus bereikbaar als
`org.kde.GiveMeHead` (zie `data/org.kde.GiveMeHead.xml`). Systeeminstellingen start hem zo nodig zelf.

## In beeld blijven

Je hoeft niet steeds recht in de camera te kijken. Na een herkenning blijft het scherm
ontgrendeld zolang er op jouw plek iets van jou te zien is:

- **Weggekeken**: een gezicht op jouw plek dat opzij, omhoog of omlaag kijkt (afgeleid uit de
  stand van ogen, neus en mond), of recht vooruit kijkt met een score net onder de drempel.
- **Gezicht buiten beeld**: een lichaam op jouw plek, ook gedeeltelijk (schouder, arm,
  achterhoofd). Dit gebruikt NanoDet-Plus (Apache 2.0) en kost ~0,2 s CPU per controle, alleen
  zolang je gezicht niet herkend wordt.

Voorwaarden, zodat het geen achterdeur wordt:

- Het moet een doorlopend spoor zijn vanaf je laatst herkende gezicht: elke controle (ongeveer
  elke seconde) iets op ongeveer dezelfde plek. Is er meer dan 2 s niets, dan telt alleen een
  herkend gezicht weer, en loopt de gewone wachttijd ("Na").
- Een onbekend gezicht dat recht in de camera kijkt, telt nooit als jij en lockt zoals altijd.
- Een lichaam ergens anders in beeld (iemand die achter je langsloopt) telt niet.
- Na `InViewMaxTime` (standaard 600 s) zonder herkend gezicht telt "in beeld" niet meer.
- Een vervaagd scherm (zachte lock) gaat alleen weg als je gezicht herkend wordt.

## Zachte lock ("eerst vervagen")

Bij "geen gezicht" komt er eerst een vervaagde laag over alle schermen die toetsenbord, muis
en touchpad opvangt. De laag fadet in en verdwijnt zacht als je terugkomt.

| Situatie | Gevolg |
|---|---|
| Jij wordt 2x achter elkaar herkend | vervaging weg |
| Niet terug binnen "Vergrendelen na" | echte lock |
| Onbekend gezicht dichtbij (≥ `NearFaceWidth`) ongeveer 2 s | echte lock |
| Onbekend gezicht verder weg | telt als "geen gezicht" |
| Meta+L | echte lock |
| Pauzeren, inscannen, gezicht verwijderen of instellingen toepassen tijdens het vervagen | geweigerd, echte lock |
| Camera weg, overlay crasht of hangt, dienst crasht of stopt | echte lock |
| Blur, toetsenbordfocus of sneltoetsblokkade niet op te zetten of weggevallen | echte lock |
| Scherm aangesloten of losgekoppeld, Overview-achtig KWin-effect, andere sessie | echte lock |
| Slaapstand of klep dicht | echte lock |

De sterkte van de blur bepaalt KWin (Systeeminstellingen › Bureaubladeffecten › Vervagen).

## Hoe snel lockt hij?

Gerekend vanaf het moment dat je uit beeld bent, met de standaard van 3 seconden:

- Zonder invoer in de laatste 3 s: ongeveer 3 tot 4 s.
- Sta je direct na het typen op: maximaal ongeveer 6 tot 7 s.
- Iemand anders neemt je plek in: ongeveer 1 tot 2 s als je al idle was. Blijft die persoon
  precies op jouw plek en typt die meteen, dan kan het tot ongeveer 6 s duren.

Na ontgrendelen, hervatten, starten of toepassen wordt 5 s niet gelockt.

## Beperkingen

Dit is een gemakslot, geen beveiliging tegen een gerichte aanval:

- Een foto of video van jou wordt als jij herkend (er is geen liveness-controle).
- Alleen het grootste gezicht telt. Zit jij het dichtst bij, dan lockt hij niet voor meekijkers.
- Is de camera bezet of defect, dan lockt hij niet (behalve als de zachte lock al loopt).
- De zachte lock is geen echt lockscherm: de sessie blijft ontgrendeld.
- Iemand met toegang tot je ontgrendelde sessie kan hem pauzeren of uitzetten.

Houd daarnaast Meta+L en de gewone schermvergrendeling na inactiviteit aan.

## Privacy

Opgeslagen worden alleen uitgesneden gezichten van 112×112 pixels, per gezicht in
`~/.local/share/gmh/faces/<id>/` (mappen 700, beelden 400). De eerste opname is ook de
miniatuur in Systeeminstellingen. Tijdens het bewaken wordt geen beeld opgeslagen. Tijdens
het inscannen gaat het camerabeeld alleen via een lokale socket naar Systeeminstellingen.
De log bevat alleen statussen, redenen en scores.

## Verwijderen

```
./install.sh --uninstall
```

Je gezichten en instellingen blijven staan; het script zegt hoe je die ook wist.

## Ontwikkelen

```
.venv/bin/python -m unittest discover tests    # dienst (geen echte lock, overlay of camera)
cmake -S kcm -B build && cmake --build build   # module (of via install.sh)
```

- `gmh/`: de dienst (Python). Beslisregels in `policy.py`, inscannen in `enroll.py`,
  D-Bus in `service.py`.
- `kcm/`: de pagina in Systeeminstellingen (C++/QML, KCMUtils, Kirigami). Engelse
  bronteksten, Nederlandse vertaling in `kcm/po/nl/`.
- `data/`: het gedeelde instellingenschema, de D-Bus-interface en het icoon.
