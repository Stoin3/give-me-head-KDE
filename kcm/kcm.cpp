#include "kcm.h"

#include <KPluginFactory>

#include <QQmlEngine>

#include <pwd.h>
#include <unistd.h>

#include "daemon.h"
#include "enrollment.h"
#include "facelocksettings.h"
#include "previewitem.h"

K_PLUGIN_CLASS_WITH_JSON(KCMFaceLock, "kcm_facelock.json")

KCMFaceLock::KCMFaceLock(QObject *parent, const KPluginMetaData &data, const QVariantList &args)
    : KQuickManagedConfigModule(parent, data)
    , m_settings(new FaceLockSettings(this))
    , m_daemon(new FaceLockDaemon(this))
    , m_enrollment(new Enrollment(this))
{
    const char *uri = "org.kde.private.kcms.facelock";
    qmlRegisterAnonymousType<FaceLockSettings>(uri, 1);
    qmlRegisterAnonymousType<FaceLockDaemon>(uri, 1);
    qmlRegisterAnonymousType<Enrollment>(uri, 1);
    qmlRegisterType<CameraPreview>(uri, 1, 0, "CameraPreview");

    setButtons(Apply | Default);

    // systemsettings kcm_facelock --args add
    if (!args.isEmpty()) {
        m_startAction = args.first().toString();
    }

    // Na een geslaagde scan de gezichtenlijst bijwerken, ook als het signaal later komt.
    connect(m_enrollment, &Enrollment::finished, m_daemon, &FaceLockDaemon::refreshFaces);
}

FaceLockSettings *KCMFaceLock::settings() const
{
    return m_settings;
}

FaceLockDaemon *KCMFaceLock::daemon() const
{
    return m_daemon;
}

Enrollment *KCMFaceLock::enrollment() const
{
    return m_enrollment;
}

QString KCMFaceLock::userName() const
{
    // Volledige naam zoals Plasma hem toont, anders de loginnaam.
    if (const passwd *entry = getpwuid(getuid())) {
        const QString gecos = QString::fromLocal8Bit(entry->pw_gecos).section(QLatin1Char(','), 0, 0).trimmed();
        return gecos.isEmpty() ? QString::fromLocal8Bit(entry->pw_name) : gecos;
    }
    return QString();
}

QString KCMFaceLock::startAction() const
{
    return m_startAction;
}

void KCMFaceLock::save()
{
    KQuickManagedConfigModule::save();
    m_daemon->reconfigure();
}

#include "kcm.moc"
