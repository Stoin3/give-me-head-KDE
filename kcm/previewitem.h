#pragma once

#include <QPointer>
#include <QQuickPaintedItem>

class Enrollment;

// Het camerabeeld in een cirkel, gespiegeld zoals een spiegel (anti-aliased rand).
class CameraPreview : public QQuickPaintedItem
{
    Q_OBJECT
    Q_PROPERTY(Enrollment *source READ source WRITE setSource NOTIFY sourceChanged)

public:
    explicit CameraPreview(QQuickItem *parent = nullptr);

    Enrollment *source() const;
    void setSource(Enrollment *source);
    void paint(QPainter *painter) override;

Q_SIGNALS:
    void sourceChanged();

private:
    QPointer<Enrollment> m_source;
};
