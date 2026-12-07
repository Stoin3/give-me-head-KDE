#include "daemon.h"

#include <KLocalizedString>

#include <QDBusConnection>
#include <QDBusMessage>
#include <QDBusPendingCallWatcher>
#include <QDBusPendingReply>
#include <QDBusServiceWatcher>
#include <QJsonArray>
#include <QJsonDocument>

namespace
{
const QString Service = QStringLiteral("org.kde.GiveMeHead");
const QString Path = QStringLiteral("/org/kde/GiveMeHead");
const QString Interface = QStringLiteral("org.kde.GiveMeHead");

QVariantList parseJson(const QString &json)
{
    return QJsonDocument::fromJson(json.toUtf8()).array().toVariantList();
}

// "GDBus.Error:org.kde.GiveMeHead.Error.Refused: geweigerd: ..." -> leesbare tekst
QString readable(const QDBusError &error)
{
    QString message = error.message();
    if (error.type() == QDBusError::ServiceUnknown || error.type() == QDBusError::NoReply
        || error.type() == QDBusError::Timeout || error.type() == QDBusError::Disconnected) {
        return i18n("The Give me Head background service is not responding.");
    }
    if (error.name() == QLatin1String("org.kde.GiveMeHead.Error.Refused")) {
        return i18n("This is not possible while the screen is faded or locked.");
    }
    if (error.name() == QLatin1String("org.kde.GiveMeHead.Error.NotFound")) {
        return i18n("This face no longer exists.");
    }
    if (!message.isEmpty()) {
        message[0] = message[0].toUpper();
    }
    return message;
}
}

GmhDaemon::GmhDaemon(QObject *parent)
    : QObject(parent)
    , m_watcher(new QDBusServiceWatcher(Service, QDBusConnection::sessionBus(), QDBusServiceWatcher::WatchForOwnerChange, this))
{
    QDBusConnection bus = QDBusConnection::sessionBus();
    bus.connect(Service, Path, Interface, QStringLiteral("StatusChanged"), this, SLOT(onStatusChanged(QString, QString, bool)));
    bus.connect(Service, Path, Interface, QStringLiteral("FacesChanged"), this, SLOT(onFacesChanged()));

    connect(m_watcher, &QDBusServiceWatcher::serviceOwnerChanged, this, [this](const QString &, const QString &, const QString &newOwner) {
        if (newOwner.isEmpty()) {
            // Gestopt (bijv. uitgeschakeld en een tijd niets te doen): niet meteen herstarten.
            m_available = false;
            Q_EMIT statusChanged();
        } else {
            refresh();
        }
    });
    refresh();
}

void GmhDaemon::call(const QString &method, const QVariantList &args, std::function<void(QDBusPendingCallWatcher *)> done)
{
    QDBusMessage message = QDBusMessage::createMethodCall(Service, Path, Interface, method);
    message.setArguments(args);
    auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(message, 15000), this);
    connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, method, done](QDBusPendingCallWatcher *watcher) {
        watcher->deleteLater();
        if (watcher->isError()) {
            const QDBusError error = watcher->error();
            if (method == QLatin1String("GetStatus")) {
                setUnavailable();
            }
            setError(readable(error));
            return;
        }
        if (done) {
            done(watcher);
        }
    });
}

void GmhDaemon::refresh()
{
    call(QStringLiteral("GetStatus"), {}, [this](QDBusPendingCallWatcher *watcher) {
        QDBusPendingReply<QString, QString, bool> reply = *watcher;
        m_available = true;
        m_loading = false;
        onStatusChanged(reply.argumentAt<0>(), reply.argumentAt<1>(), reply.argumentAt<2>());
        refreshFaces();
        call(QStringLiteral("ListCameras"), {}, [this](QDBusPendingCallWatcher *watcher) {
            QDBusPendingReply<QString> reply = *watcher;
            m_cameras = parseJson(reply.value());
            Q_EMIT camerasChanged();
        });
    });
}

void GmhDaemon::refreshFaces()
{
    call(QStringLiteral("ListFaces"), {}, [this](QDBusPendingCallWatcher *watcher) {
        QDBusPendingReply<QString> reply = *watcher;
        m_faces = parseJson(reply.value());
        Q_EMIT facesChanged();
    });
}

void GmhDaemon::onStatusChanged(const QString &state, const QString &text, bool paused)
{
    m_available = true;
    m_loading = false;
    m_state = state;
    m_stateText = text;
    m_paused = paused;
    Q_EMIT statusChanged();
}

void GmhDaemon::onFacesChanged()
{
    refreshFaces();
}

void GmhDaemon::setPaused(bool paused)
{
    call(paused ? QStringLiteral("Pause") : QStringLiteral("Resume"), {});
}

void GmhDaemon::renameFace(const QString &id, const QString &name)
{
    call(QStringLiteral("RenameFace"), {id, name});
}

void GmhDaemon::removeFace(const QString &id)
{
    call(QStringLiteral("RemoveFace"), {id});
}

void GmhDaemon::reconfigure()
{
    call(QStringLiteral("Reconfigure"), {}, [this](QDBusPendingCallWatcher *) {
        refresh();
    });
}

void GmhDaemon::setError(const QString &message)
{
    if (m_error != message) {
        m_error = message;
        Q_EMIT errorChanged();
    }
}

void GmhDaemon::clearError()
{
    setError(QString());
}

void GmhDaemon::setUnavailable()
{
    m_available = false;
    m_loading = false;
    Q_EMIT statusChanged();
}
