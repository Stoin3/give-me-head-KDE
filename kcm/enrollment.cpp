#include "enrollment.h"

#include <KLocalizedString>

#include <QDBusConnection>
#include <QDBusMessage>
#include <QDBusPendingCallWatcher>
#include <QDBusPendingReply>
#include <QDBusUnixFileDescriptor>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QSocketNotifier>
#include <QtEndian>

#include <cerrno>
#include <fcntl.h>
#include <sys/socket.h>
#include <unistd.h>

namespace
{
const QString Service = QStringLiteral("org.kde.GiveMeHead");
const QString Path = QStringLiteral("/org/kde/GiveMeHead");
const QString Interface = QStringLiteral("org.kde.GiveMeHead");
constexpr int MaxPacket = 1 << 20;

void callDaemon(const QString &method)
{
    QDBusConnection::sessionBus().asyncCall(QDBusMessage::createMethodCall(Service, Path, Interface, method));
}
}

Enrollment::Enrollment(QObject *parent)
    : QObject(parent)
{
    m_buffer.resize(MaxPacket);
}

Enrollment::~Enrollment()
{
    close();
}

void Enrollment::reset()
{
    m_phase = QStringLiteral("starting");
    m_hint.clear();
    m_hintCode = QStringLiteral("starting");
    m_errorFaceName.clear();
    m_ticks.clear();
    m_progress = 0;
    m_hasFace = false;
    m_hasPose = false;
    m_canFinish = false;
    m_samples = 0;
    m_faceId.clear();
    m_frame = QImage();
    Q_EMIT frameChanged();
    Q_EMIT changed();
}

void Enrollment::start(const QString &faceId, const QString &name)
{
    close();
    reset();
    QDBusMessage message = QDBusMessage::createMethodCall(Service, Path, Interface, QStringLiteral("StartEnrollment"));
    message.setArguments({faceId, name});
    auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(message, 20000), this);
    connect(watcher, &QDBusPendingCallWatcher::finished, this, [this](QDBusPendingCallWatcher *watcher) {
        watcher->deleteLater();
        QDBusPendingReply<QDBusUnixFileDescriptor> reply = *watcher;
        if (reply.isError()) {
            QString message = reply.error().message();
            if (message.isEmpty() || reply.error().type() == QDBusError::ServiceUnknown) {
                message = i18n("The Give me Head background service is not responding.");
            } else if (reply.error().name() == QLatin1String("org.kde.GiveMeHead.Error.Refused")) {
                message = i18n("Faces cannot be scanned while the screen is faded or locked.");
            }
            fail(message);
            return;
        }
        if (m_phase != QLatin1String("starting")) {
            return; // intussen geannuleerd
        }
        // QDBusUnixFileDescriptor sluit zijn kopie zelf; wij houden een eigen kopie.
        m_fd = fcntl(reply.value().fileDescriptor(), F_DUPFD_CLOEXEC, 0);
        if (m_fd < 0) {
            fail(i18n("The camera preview could not be opened."));
            return;
        }
        fcntl(m_fd, F_SETFL, fcntl(m_fd, F_GETFL) | O_NONBLOCK);
        m_notifier = new QSocketNotifier(m_fd, QSocketNotifier::Read, this);
        connect(m_notifier, &QSocketNotifier::activated, this, &Enrollment::onReadable);
        Q_EMIT changed();
    });
}

void Enrollment::onReadable()
{
    // Alles uitlezen wat er staat; alleen het laatste beeld decoderen.
    QByteArray latestFrame;
    bool frameSeen = false;
    for (;;) {
        const ssize_t size = recv(m_fd, m_buffer.data(), m_buffer.size(), MSG_DONTWAIT);
        if (size < 0) {
            if (errno == EINTR) {
                continue;
            }
            if (errno == EAGAIN) {
                break;
            }
            fail(i18n("The connection to the background service was lost."));
            return;
        }
        if (size == 0) {
            if (m_phase != QLatin1String("done") && m_phase != QLatin1String("error")) {
                fail(i18n("The background service stopped the scan."));
            } else {
                close();
                Q_EMIT changed();
            }
            return;
        }
        const QByteArray packet = QByteArray::fromRawData(m_buffer.constData(), size);
        if (size < 4) {
            continue;
        }
        const quint32 length = qFromLittleEndian<quint32>(packet.constData());
        if (4 + qsizetype(length) > size) {
            continue;
        }
        handle(packet.mid(4, length));
        if (4 + qsizetype(length) < size) {
            latestFrame = packet.mid(4 + length); // kopie: de buffer wordt hergebruikt
            frameSeen = true;
        }
        if (m_fd < 0) {
            return;
        }
    }
    if (frameSeen) {
        QImage image;
        if (image.loadFromData(latestFrame, "JPEG")) {
            m_frame = image;
            Q_EMIT frameChanged();
        }
    }
}

void Enrollment::handle(const QByteArray &json)
{
    const QJsonObject meta = QJsonDocument::fromJson(json).object();
    if (meta.isEmpty()) {
        return;
    }
    m_phase = meta.value(QLatin1String("phase")).toString();
    m_hint = meta.value(QLatin1String("hint")).toString();
    m_hintCode = meta.value(QLatin1String("hintCode")).toString();
    m_errorFaceName = meta.value(QLatin1String("faceName")).toString();
    m_ticks = meta.value(QLatin1String("ticks")).toString();
    m_progress = meta.value(QLatin1String("progress")).toDouble();
    m_canFinish = meta.value(QLatin1String("canFinish")).toBool();
    m_samples = meta.value(QLatin1String("samples")).toInt(m_samples);
    const QJsonArray face = meta.value(QLatin1String("face")).toArray();
    m_hasFace = face.size() == 4;
    if (m_hasFace) {
        m_faceRect = QRectF(face[0].toDouble(), face[1].toDouble(), face[2].toDouble(), face[3].toDouble());
    }
    const QJsonArray pose = meta.value(QLatin1String("pose")).toArray();
    m_hasPose = pose.size() == 2;
    if (m_hasPose) {
        m_pose = QPointF(pose[0].toDouble(), pose[1].toDouble());
    }
    if (m_phase == QLatin1String("done")) {
        m_faceId = meta.value(QLatin1String("faceId")).toString();
        Q_EMIT changed();
        Q_EMIT finished(m_faceId);
        close();
    } else if (m_phase == QLatin1String("error")) {
        close();
    }
    Q_EMIT changed();
}

void Enrollment::finish()
{
    if (active()) {
        callDaemon(QStringLiteral("FinishEnrollment"));
    }
}

void Enrollment::cancel()
{
    const bool wasRunning = active() || m_phase == QLatin1String("starting");
    close();
    if (wasRunning) {
        // Het sluiten van de socket breekt de sessie al af; dit is voor de zekerheid.
        callDaemon(QStringLiteral("CancelEnrollment"));
    }
    m_phase = QStringLiteral("idle");
    Q_EMIT changed();
}

void Enrollment::fail(const QString &message)
{
    close();
    m_phase = QStringLiteral("error");
    m_hint = message;
    m_hintCode.clear(); // geen code: de tekst zelf tonen
    Q_EMIT changed();
}

void Enrollment::close()
{
    if (m_notifier) {
        m_notifier->setEnabled(false);
        m_notifier->deleteLater();
        m_notifier = nullptr;
    }
    if (m_fd >= 0) {
        ::close(m_fd);
        m_fd = -1;
    }
}
