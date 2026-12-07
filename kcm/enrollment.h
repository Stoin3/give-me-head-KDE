#pragma once

#include <QImage>
#include <QObject>
#include <QPointF>
#include <QRectF>

class QSocketNotifier;

// Eén inscansessie: de dienst stuurt over een SOCK_SEQPACKET-socket pakketten
// <u32 lengte><JSON><JPEG>. Alleen het nieuwste frame wordt gedecodeerd.
class Enrollment : public QObject
{
    Q_OBJECT
    Q_PROPERTY(bool active READ active NOTIFY changed)
    Q_PROPERTY(QString phase READ phase NOTIFY changed)
    Q_PROPERTY(QString hint READ hint NOTIFY changed)
    Q_PROPERTY(QString hintCode READ hintCode NOTIFY changed)
    Q_PROPERTY(QString errorFaceName READ errorFaceName NOTIFY changed)
    Q_PROPERTY(QString ticks READ ticks NOTIFY changed)
    Q_PROPERTY(double progress READ progress NOTIFY changed)
    Q_PROPERTY(bool hasFace READ hasFace NOTIFY changed)
    Q_PROPERTY(QRectF faceRect READ faceRect NOTIFY changed)
    Q_PROPERTY(bool hasPose READ hasPose NOTIFY changed)
    Q_PROPERTY(QPointF pose READ pose NOTIFY changed)
    Q_PROPERTY(bool canFinish READ canFinish NOTIFY changed)
    Q_PROPERTY(int samples READ samples NOTIFY changed)
    Q_PROPERTY(QString faceId READ faceId NOTIFY changed)
    Q_PROPERTY(bool hasFrame READ hasFrame NOTIFY frameChanged)

public:
    explicit Enrollment(QObject *parent = nullptr);
    ~Enrollment() override;

    bool active() const { return m_fd >= 0; }
    QString phase() const { return m_phase; }
    QString hint() const { return m_hint; }
    QString hintCode() const { return m_hintCode; }
    QString errorFaceName() const { return m_errorFaceName; }
    QString ticks() const { return m_ticks; }
    double progress() const { return m_progress; }
    bool hasFace() const { return m_hasFace; }
    QRectF faceRect() const { return m_faceRect; }
    bool hasPose() const { return m_hasPose; }
    QPointF pose() const { return m_pose; }
    bool canFinish() const { return m_canFinish; }
    int samples() const { return m_samples; }
    QString faceId() const { return m_faceId; }
    bool hasFrame() const { return !m_frame.isNull(); }
    QImage frame() const { return m_frame; }

    // faceId leeg: nieuw gezicht met deze naam. Anders: bestaand gezicht verbeteren.
    Q_INVOKABLE void start(const QString &faceId, const QString &name);
    Q_INVOKABLE void finish();
    Q_INVOKABLE void cancel();

Q_SIGNALS:
    void changed();
    void frameChanged();
    void finished(const QString &faceId);

private:
    void onReadable();
    void handle(const QByteArray &packet);
    void close();
    void fail(const QString &message);
    void reset();

    int m_fd = -1;
    QSocketNotifier *m_notifier = nullptr;
    QByteArray m_buffer;
    QString m_phase = QStringLiteral("idle");
    QString m_hint;
    QString m_hintCode;
    QString m_errorFaceName;
    QString m_ticks;
    double m_progress = 0;
    bool m_hasFace = false;
    QRectF m_faceRect;
    bool m_hasPose = false;
    QPointF m_pose;
    bool m_canFinish = false;
    int m_samples = 0;
    QString m_faceId;
    QImage m_frame;
};
