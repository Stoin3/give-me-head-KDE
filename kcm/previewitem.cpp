#include "previewitem.h"

#include <QPainter>

#include "enrollment.h"

CameraPreview::CameraPreview(QQuickItem *parent)
    : QQuickPaintedItem(parent)
{
    setAntialiasing(true);
    setOpaquePainting(false);
}

Enrollment *CameraPreview::source() const
{
    return m_source;
}

void CameraPreview::setSource(Enrollment *source)
{
    if (m_source == source) {
        return;
    }
    if (m_source) {
        disconnect(m_source, nullptr, this, nullptr);
    }
    m_source = source;
    if (m_source) {
        connect(m_source, &Enrollment::frameChanged, this, [this] {
            update();
        });
    }
    update();
    Q_EMIT sourceChanged();
}

void CameraPreview::paint(QPainter *painter)
{
    if (!m_source || !m_source->hasFrame()) {
        return;
    }
    const QImage frame = m_source->frame();
    const qreal side = qMin(width(), height());
    const QRectF circle((width() - side) / 2, (height() - side) / 2, side, side);

    // Vierkant beeld zo schalen dat het de cirkel vult, en horizontaal spiegelen.
    const qreal scale = side / qMin(frame.width(), frame.height());
    QTransform transform;
    transform.translate(circle.right(), circle.top());
    transform.scale(-scale, scale);
    transform.translate(-(frame.width() - side / scale) / 2, -(frame.height() - side / scale) / 2);

    QBrush brush(frame);
    brush.setTransform(transform);
    painter->setRenderHints(QPainter::Antialiasing | QPainter::SmoothPixmapTransform);
    painter->setPen(Qt::NoPen);
    painter->setBrush(brush);
    painter->drawEllipse(circle);
}
