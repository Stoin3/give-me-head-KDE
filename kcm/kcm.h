#pragma once

#include <KQuickManagedConfigModule>

#include "daemon.h"
#include "enrollment.h"
#include "gmhsettings.h"

class KCMGmh : public KQuickManagedConfigModule
{
    Q_OBJECT
    Q_PROPERTY(GmhSettings *settings READ settings CONSTANT)
    Q_PROPERTY(GmhDaemon *daemon READ daemon CONSTANT)
    Q_PROPERTY(Enrollment *enrollment READ enrollment CONSTANT)
    Q_PROPERTY(QString userName READ userName CONSTANT)
    Q_PROPERTY(QString startAction READ startAction CONSTANT)

public:
    KCMGmh(QObject *parent, const KPluginMetaData &data, const QVariantList &args);

    GmhSettings *settings() const;
    GmhDaemon *daemon() const;
    Enrollment *enrollment() const;
    QString userName() const;
    QString startAction() const;

public Q_SLOTS:
    void save() override;

private:
    GmhSettings *m_settings;
    GmhDaemon *m_daemon;
    Enrollment *m_enrollment;
    QString m_startAction;
};
