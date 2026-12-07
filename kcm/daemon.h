#pragma once

#include <QObject>
#include <QVariantList>

class QDBusPendingCallWatcher;
class QDBusServiceWatcher;

// De achtergronddienst org.kde.FaceLock. Alle aanroepen zijn asynchroon; een
// aanroep start de dienst zo nodig (D-Bus-activatie).
class FaceLockDaemon : public QObject
{
    Q_OBJECT
    Q_PROPERTY(bool available READ available NOTIFY statusChanged)
    Q_PROPERTY(bool loading READ loading NOTIFY statusChanged)
    Q_PROPERTY(QString state READ state NOTIFY statusChanged)
    Q_PROPERTY(QString stateText READ stateText NOTIFY statusChanged)
    Q_PROPERTY(bool paused READ paused NOTIFY statusChanged)
    Q_PROPERTY(QString error READ error NOTIFY errorChanged)
    Q_PROPERTY(QVariantList faces READ faces NOTIFY facesChanged)
    Q_PROPERTY(QVariantList cameras READ cameras NOTIFY camerasChanged)

public:
    explicit FaceLockDaemon(QObject *parent = nullptr);

    bool available() const { return m_available; }
    bool loading() const { return m_loading; }
    QString state() const { return m_state; }
    QString stateText() const { return m_stateText; }
    bool paused() const { return m_paused; }
    QString error() const { return m_error; }
    QVariantList faces() const { return m_faces; }
    QVariantList cameras() const { return m_cameras; }

    Q_INVOKABLE void refresh();
    Q_INVOKABLE void refreshFaces();
    Q_INVOKABLE void setPaused(bool paused);
    Q_INVOKABLE void renameFace(const QString &id, const QString &name);
    Q_INVOKABLE void removeFace(const QString &id);
    Q_INVOKABLE void clearError();
    void reconfigure();

Q_SIGNALS:
    void statusChanged();
    void errorChanged();
    void facesChanged();
    void camerasChanged();

private Q_SLOTS:
    void onStatusChanged(const QString &state, const QString &text, bool paused);
    void onFacesChanged();

private:
    void call(const QString &method, const QVariantList &args, std::function<void(QDBusPendingCallWatcher *)> done = {});
    void setError(const QString &message);
    void setUnavailable();

    QDBusServiceWatcher *m_watcher;
    bool m_available = false;
    bool m_loading = true;
    QString m_state;
    QString m_stateText;
    bool m_paused = false;
    QString m_error;
    QVariantList m_faces;
    QVariantList m_cameras;
};
