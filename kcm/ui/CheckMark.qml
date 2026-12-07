import QtQuick

import org.kde.kirigami as Kirigami

// Vinkje dat zichzelf tekent (progress 0 -> 1).
Canvas {
    id: canvas

    property real progress: 0
    property color color: Kirigami.Theme.positiveTextColor

    onProgressChanged: requestPaint()
    onColorChanged: requestPaint()

    onPaint: {
        const ctx = getContext("2d")
        ctx.reset()
        if (progress <= 0) {
            return
        }
        const points = [[0.27, 0.53], [0.43, 0.68], [0.74, 0.35]]
        const p = points.map(([x, y]) => [x * width, y * height])
        const first = Math.hypot(p[1][0] - p[0][0], p[1][1] - p[0][1])
        const second = Math.hypot(p[2][0] - p[1][0], p[2][1] - p[1][1])
        let remaining = progress * (first + second)

        ctx.lineWidth = width * 0.075
        ctx.lineCap = "round"
        ctx.lineJoin = "round"
        ctx.strokeStyle = color
        ctx.beginPath()
        ctx.moveTo(p[0][0], p[0][1])
        const part = Math.min(1, remaining / first)
        ctx.lineTo(p[0][0] + (p[1][0] - p[0][0]) * part, p[0][1] + (p[1][1] - p[0][1]) * part)
        remaining -= first
        if (remaining > 0) {
            const rest = Math.min(1, remaining / second)
            ctx.lineTo(p[1][0] + (p[2][0] - p[1][0]) * rest, p[1][1] + (p[2][1] - p[1][1]) * rest)
        }
        ctx.stroke()
    }
}
