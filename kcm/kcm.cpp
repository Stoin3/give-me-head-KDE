#include "kcm.h"

#include <KPluginFactory>

#include <QQmlEngine>

#include <pwd.h>
#include <unistd.h>

#include "daemon.h"
#include "enrollment.h"
#include "gmhsettings.h"
#include "previewitem.h"

K_PLUGIN_CLASS_WITH_JSON(KCMGmh, "kcm_gmh.json")

KCMGmh::KCMGmh(QObject *parent, const KPluginMetaData &data, const QVariantList &args)
    : KQuickManagedConfigModule(parent, data)
    , m_settings(new GmhSettings(this))
    , m_daemon(new GmhDaemon(this))
    , m_enrollment(new Enrollment(this))
{
    const char *uri = "org.kde.private.kcms.gmh";
    qmlRegisterAnonymousType<GmhSettings>(uri, 1);
    qmlRegisterAnonymousType<GmhDaemon>(uri, 1);
    qmlRegisterAnonymousType<Enrollment>(uri, 1);
    qmlRegisterType<CameraPreview>(uri, 1, 0, "CameraPreview");

    setButtons(Apply | Default);

    // systemsettings kcm_gmh --args add
    if (!args.isEmpty()) {
        m_startAction = args.first().toString();
    }

    // Na een geslaagde scan de gezichtenlijst bijwerken, ook als het signaal later komt.
    connect(m_enrollment, &Enrollment::finished, m_daemon, &GmhDaemon::refreshFaces);
}

GmhSettings *KCMGmh::settings() const
{
    return m_settings;
}

GmhDaemon *KCMGmh::daemon() const
{
    return m_daemon;
}

Enrollment *KCMGmh::enrollment() const
{
    return m_enrollment;
}

QString KCMGmh::userName() const
{
    // Volledige naam zoals Plasma hem toont, anders de loginnaam.
    if (const passwd *entry = getpwuid(getuid())) {
        const QString gecos = QString::fromLocal8Bit(entry->pw_gecos).section(QLatin1Char(','), 0, 0).trimmed();
        return gecos.isEmpty() ? QString::fromLocal8Bit(entry->pw_name) : gecos;
    }
    return QString();
}

QString KCMGmh::startAction() const
{
    return m_startAction;
}

void KCMGmh::save()
{
    KQuickManagedConfigModule::save();
    m_daemon->reconfigure();
}

#include "kcm.moc"
