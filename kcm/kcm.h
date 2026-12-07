#pragma once

#include <KQuickManagedConfigModule>

#include "daemon.h"
#include "enrollment.h"
#include "facelocksettings.h"

class KCMFaceLock : public KQuickManagedConfigModule
{
    Q_OBJECT
    Q_PROPERTY(FaceLockSettings *settings READ settings CONSTANT)
    Q_PROPERTY(FaceLockDaemon *daemon READ daemon CONSTANT)
    Q_PROPERTY(Enrollment *enrollment READ enrollment CONSTANT)
    Q_PROPERTY(QString userName READ userName CONSTANT)
    Q_PROPERTY(QString startAction READ startAction CONSTANT)

public:
    KCMFaceLock(QObject *parent, const KPluginMetaData &data, const QVariantList &args);

    FaceLockSettings *settings() const;
    FaceLockDaemon *daemon() const;
    Enrollment *enrollment() const;
    QString userName() const;
    QString startAction() const;

public Q_SLOTS:
    void save() override;

private:
    FaceLockSettings *m_settings;
    FaceLockDaemon *m_daemon;
    Enrollment *m_enrollment;
    QString m_startAction;
};
