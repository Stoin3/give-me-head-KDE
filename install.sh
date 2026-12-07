#!/bin/sh
# Installeert Give me Head (GMH) voor de huidige gebruiker.
#
#   ./install.sh              alles in je thuismap, geen sudo. De pagina in
#                             Systeeminstellingen verschijnt na één keer uit- en inloggen.
#   ./install.sh --system     de Systeeminstellingen-module in /usr (vraagt om sudo),
#                             meteen zichtbaar. De dienst blijft in je thuismap.
#   ./install.sh --uninstall  alles weer verwijderen (je gezichten blijven bewaard).
set -eu
project=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$project"

mode=user
case "${1:-}" in
    --system) mode=system ;;
    --uninstall) mode=uninstall ;;
    "") ;;
    *) echo "gebruik: $0 [--system | --uninstall]" >&2; exit 2 ;;
esac

config="${XDG_CONFIG_HOME:-$HOME/.config}"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
userprefix="$HOME/.local"
plugin="lib64/qt6/plugins/plasma/kcms/systemsettings/kcm_gmh.so"
kcmfiles="$plugin
share/locale/nl/LC_MESSAGES/kcm_gmh.mo
share/icons/hicolor/scalable/apps/gmh.svg
share/applications/kcm_gmh.desktop"

remove_kcm() {
    for file in $kcmfiles; do
        rm -f "$userprefix/$file"
        if [ -e "/usr/$file" ]; then
            sudo rm -f "/usr/$file"
        fi
    done
    rm -f "$config/environment.d/90-gmh.conf"
}

# De oude installatie van voor de naamswijziging (FaceID / facelock) opruimen.
# Gezichten en instellingen neemt de dienst zelf over bij de eerste start.
remove_legacy() {
    systemctl --user disable --now facelock 2>/dev/null || true
    rm -f "$config/systemd/user/facelock.service" "$HOME/.local/bin/facelock" \
          "$data/dbus-1/services/org.kde.FaceLock.service" "$config/environment.d/90-facelock.conf"
    for file in lib64/qt6/plugins/plasma/kcms/systemsettings/kcm_facelock.so \
                share/locale/nl/LC_MESSAGES/kcm_facelock.mo \
                share/icons/hicolor/scalable/apps/facelock.svg \
                share/applications/kcm_facelock.desktop; do
        rm -f "$userprefix/$file"
        if [ -e "/usr/$file" ]; then
            sudo rm -f "/usr/$file"
        fi
    done
}

if [ "$mode" = uninstall ]; then
    systemctl --user disable --now gmh 2>/dev/null || true
    rm -f "$config/systemd/user/gmh.service" "$HOME/.local/bin/gmh" \
          "$data/dbus-1/services/org.kde.GiveMeHead.service"
    remove_kcm
    systemctl --user daemon-reload
    echo "Verwijderd. Je gezichten staan nog in $data/gmh en je instellingen in $config/gmhrc."
    echo "Ook die weg? rm -rf '$data/gmh' '$config/gmhrc'"
    exit 0
fi

# --- 1. Python-omgeving voor de dienst ---
echo "• Python-omgeving"
[ -x .venv/bin/python ] || python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -q --disable-pip-version-check --only-binary=:all: -r requirements.txt  # werkt ook als .venv is verplaatst

# --- 2. Modellen (gecontroleerd met sha256) ---
echo "• Modellen"
mkdir -p models
check() { echo "$2  $1" | sha256sum -c --status 2>/dev/null; }

yunet=models/face_detection_yunet_2023mar.onnx
yunet_sum=8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4
if ! check "$yunet" "$yunet_sum"; then
    curl -sSfL -o "$yunet" \
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
    check "$yunet" "$yunet_sum" || { echo "controlesom van $yunet klopt niet" >&2; exit 1; }
fi

# MobileFaceNet (ArcFace, WebFace600K) uit InsightFace's buffalo_s-pakket.
# Licentie van InsightFace: alleen voor niet-commercieel gebruik.
mbf=models/w600k_mbf.onnx
mbf_sum=9cc6e4a75f0e2bf0b1aed94578f144d15175f357bdc05e815e5c4a02b319eb4f
if ! check "$mbf" "$mbf_sum"; then
    download=$(mktemp -d)
    trap 'rm -rf "$download"' EXIT
    echo "  MobileFaceNet downloaden (pakket van 122 MB, alleen 13 MB wordt bewaard)"
    curl -sSfL -o "$download/buffalo_s.zip" \
        "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_s.zip"
    echo "d85a87f503f691807cd8bb97128bdf7a0660326cd9cd02657127fa978bab8b5e  $download/buffalo_s.zip" \
        | sha256sum -c --status || { echo "controlesom van buffalo_s.zip klopt niet" >&2; exit 1; }
    python3 -I -c 'import sys, zipfile; open(sys.argv[2], "wb").write(zipfile.ZipFile(sys.argv[1]).read("w600k_mbf.onnx"))' \
        "$download/buffalo_s.zip" "$mbf"
    check "$mbf" "$mbf_sum" || { echo "controlesom van $mbf klopt niet" >&2; exit 1; }
fi

# NanoDet-Plus (Apache 2.0) uit OpenCV Zoo: ziet je lichaam als je gezicht niet te zien is.
nanodet=models/object_detection_nanodet_2022nov.onnx
nanodet_sum=4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186
if ! check "$nanodet" "$nanodet_sum"; then
    curl -sSfL -o "$nanodet" \
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/object_detection_nanodet/object_detection_nanodet_2022nov.onnx"
    check "$nanodet" "$nanodet_sum" || { echo "controlesom van $nanodet klopt niet" >&2; exit 1; }
fi

remove_legacy

# --- 3. Dienst, D-Bus-activatie en het commando 'gmh' ---
echo "• Achtergronddienst"
mkdir -p "$config/systemd/user" "$data/dbus-1/services" "$HOME/.local/bin"
sed "s|@PROJECT@|$project|g" gmh.service.in > "$config/systemd/user/gmh.service"
cat > "$data/dbus-1/services/org.kde.GiveMeHead.service" <<EOF
[D-BUS Service]
Name=org.kde.GiveMeHead
Exec=/bin/false
SystemdService=gmh.service
EOF
# De sessiebus leest nieuwe service-bestanden pas na een herlaadopdracht.
gdbus call --session -d org.freedesktop.DBus -o /org/freedesktop/DBus \
    -m org.freedesktop.DBus.ReloadConfig >/dev/null 2>&1 || true
cat > "$HOME/.local/bin/gmh" <<EOF
#!/bin/sh
PYTHONPATH="$project" OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 exec "$project/.venv/bin/python" -m gmh "\$@"
EOF
chmod 755 "$HOME/.local/bin/gmh"

# --- 4. De pagina in Systeeminstellingen ---
echo "• Systeeminstellingen-module bouwen"
build="$project/kcm/build"
stage="$build/stage"
rm -rf "$stage"
if command -v cmake >/dev/null && command -v c++ >/dev/null \
        && [ -e /usr/share/ECM/cmake/ECMConfig.cmake ] && [ -e /usr/include/KF6/KCMUtilsQuick ]; then
    cmake -S kcm -B "$build" -G "Unix Makefiles" -DCMAKE_BUILD_TYPE=Release \
          -DCMAKE_INSTALL_PREFIX=/usr -DBUILD_TESTING=OFF >/dev/null
    cmake --build "$build" -j"$(nproc)" >/dev/null
    DESTDIR="$stage" cmake --install "$build" >/dev/null
elif command -v podman >/dev/null; then
    fedora=$(. /etc/os-release && echo "$VERSION_ID")
    echo "  (in een Fedora $fedora-container, je systeem blijft schoon)"
    mkdir -p "$build"
    podman build -t gmh-kcm-build --build-arg FEDORA="$fedora" -f kcm/Containerfile kcm \
        >"$build/container.log" 2>&1 || { tail -20 "$build/container.log" >&2; exit 1; }
    host_qt=$(rpm -q --qf '%{VERSION}' qt6-qtbase | cut -d. -f1,2)
    box_qt=$(podman run --rm gmh-kcm-build rpm -q --qf '%{VERSION}' qt6-qtbase | cut -d. -f1,2)
    if [ "$host_qt" != "$box_qt" ]; then
        echo "  Qt in de container ($box_qt) wijkt af van je systeem ($host_qt)." >&2
        echo "  Werk je systeem bij (sudo dnf upgrade) en probeer het opnieuw." >&2
        exit 1
    fi
    mkdir -p "$build"
    # label=disable: SELinux-labels van je bestanden blijven zoals ze zijn (geen :Z-herlabeling).
    podman run --rm --security-opt label=disable -v "$project:/src:ro" -v "$build:/build" gmh-kcm-build sh -c \
        'cmake -S /src/kcm -B /build/podman -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr -DBUILD_TESTING=OFF >/dev/null &&
         cmake --build /build/podman >/dev/null && DESTDIR=/build/stage cmake --install /build/podman >/dev/null'
else
    echo "Kan de module niet bouwen: installeer podman, of de ontwikkelpakketten:" >&2
    echo "  sudo dnf install gcc-c++ cmake extra-cmake-modules gettext qt6-qtbase-devel qt6-qtdeclarative-devel kf6-kcmutils-devel kf6-ki18n-devel kf6-kcoreaddons-devel kf6-kconfig-devel" >&2
    exit 1
fi

remove_kcm
if [ "$mode" = system ]; then
    echo "• Module installeren in /usr (sudo)"
    for file in $kcmfiles; do
        sudo install -Dm644 "$stage/usr/$file" "/usr/$file"
    done
else
    for file in $kcmfiles; do
        install -Dm644 "$stage/usr/$file" "$userprefix/$file"
    done
    # Plasma laadt modules uit je thuismap alleen met dit pad (geldt vanaf de volgende login).
    mkdir -p "$config/environment.d"
    echo "QT_PLUGIN_PATH=$userprefix/lib64/qt6/plugins\${QT_PLUGIN_PATH:+:\$QT_PLUGIN_PATH}" \
        > "$config/environment.d/90-gmh.conf"
fi
command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1 || true

# --- 5. Starten ---
systemctl --user daemon-reload
systemctl --user enable gmh >/dev/null 2>&1
systemctl --user restart gmh

echo
echo "Klaar. Open Systeeminstellingen > Beveiliging & privacy > Give me Head"
echo "en kies ‘Gezicht toevoegen’. Zonder ingesteld gezicht lockt er niets."
if [ "$mode" = user ]; then
    echo
    echo "Log één keer uit en weer in om de pagina te zien. Of open hem nu meteen met:"
    echo "  QT_PLUGIN_PATH=$userprefix/lib64/qt6/plugins systemsettings kcm_gmh"
fi
