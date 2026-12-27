"""Generate high-DPI anti-aliased app icon for 本地合规脱敏 (folded doc + redaction bars + shield badge)."""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw

OUT_ICO = Path(__file__).resolve().parent.parent / "src" / "desensitizer" / "web" / "app.ico"
OUT_PNG = Path(__file__).resolve().parent.parent / "src" / "desensitizer" / "web" / "app_icon.png"


def _make_background(size: int) -> Image.Image:
    # Subtle diagonal gradient: deep slate-navy (#0f172a) -> royal blue (#1d4ed8)
    base = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = base.load()
    denom = float(max(1, (size - 1) * 2))
    for y in range(size):
        for x in range(size):
            t = (x * 0.55 + y * 1.45) / denom
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            r = int(15 + (37 - 15) * t)
            g = int(23 + (99 - 23) * t)
            b = int(42 + (235 - 42) * t)
            px[x, y] = (r, g, b, 255)

    # Rounded-square squircle mask with comfortable outer padding
    pad = int(size * 0.04)
    radius = int(size * 0.22)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=255,
    )
    base.putalpha(mask)

    # Subtle inner border sheen
    border = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(border).rounded_rectangle(
        [pad + 2, pad + 2, size - pad - 2, size - pad - 2],
        radius=radius,
        outline=(148, 197, 255, 48),
        width=max(2, size // 128),
    )
    return Image.alpha_composite(base, border)


def _draw_document(canvas: Image.Image, s: int) -> Image.Image:
    # White folded-corner document centered slightly left-up to balance bottom-right badge
    left = int(s * 0.22)
    top = int(s * 0.16)
    right = int(s * 0.72)
    bottom = int(s * 0.84)
    fold = int(s * 0.14)
    r = int(s * 0.045)

    # Soft drop shadow matching exact folded-corner polygon
    shadow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sx = int(s * 0.014)
    sy = int(s * 0.026)
    shadow_poly = [
        (left + sx, top + r + sy),
        (left + r + sx, top + sy),
        (right - fold + sx, top + sy),
        (right + sx, top + fold + sy),
        (right + sx, bottom - r + sy),
        (right - r + sx, bottom + sy),
        (left + r + sx, bottom + sy),
        (left + sx, bottom - r + sy),
    ]
    sd.polygon(shadow_poly, fill=(2, 6, 23, 82))
    sd.ellipse([left + sx, top + sy, left + 2 * r + sx, top + 2 * r + sy], fill=(2, 6, 23, 82))
    sd.ellipse([left + sx, bottom - 2 * r + sy, left + 2 * r + sx, bottom + sy], fill=(2, 6, 23, 82))
    sd.ellipse([right - 2 * r + sx, bottom - 2 * r + sy, right + sx, bottom + sy], fill=(2, 6, 23, 82))
    canvas = Image.alpha_composite(canvas, shadow)

    doc_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(doc_layer)

    # Main document polygon with folded top-right corner
    doc_poly = [
        (left, top + r),
        (left + r, top),
        (right - fold, top),
        (right, top + fold),
        (right, bottom - r),
        (right - r, bottom),
        (left + r, bottom),
        (left, bottom - r),
    ]
    d.polygon(doc_poly, fill=(248, 250, 252, 255))
    # Smooth corners on left-top, left-bottom, right-bottom
    d.ellipse([left, top, left + 2 * r, top + 2 * r], fill=(248, 250, 252, 255))
    d.ellipse([left, bottom - 2 * r, left + 2 * r, bottom], fill=(248, 250, 252, 255))
    d.ellipse([right - 2 * r, bottom - 2 * r, right, bottom], fill=(248, 250, 252, 255))

    # Folded corner flap (cool slate-blue)
    flap = [
        (right - fold, top),
        (right - fold, top + fold),
        (right, top + fold),
    ]
    d.polygon(flap, fill=(203, 213, 225, 255))

    # Content / redaction bars inside document
    bar_x = int(s * 0.30)
    bar_h = int(s * 0.056)
    bar_r = bar_h // 2

    # Line 1: muted short heading bar
    y1 = int(s * 0.30)
    d.rounded_rectangle([bar_x, y1, int(s * 0.52), y1 + int(bar_h * 0.78)], radius=bar_r, fill=(148, 163, 184, 210))

    # Line 2: primary dark REDACTED bar (strong visual anchor!)
    y2 = int(s * 0.42)
    d.rounded_rectangle([bar_x, y2, int(s * 0.64), y2 + bar_h], radius=bar_r, fill=(15, 23, 42, 255))

    # Line 3: secondary dark REDACTED bar (shorter)
    y3 = int(s * 0.54)
    d.rounded_rectangle([bar_x, y3, int(s * 0.56), y3 + bar_h], radius=bar_r, fill=(30, 41, 59, 238))

    # Line 4: light muted body line
    y4 = int(s * 0.665)
    d.rounded_rectangle([bar_x, y4, int(s * 0.48), y4 + int(bar_h * 0.74)], radius=bar_r, fill=(203, 213, 225, 255))

    return Image.alpha_composite(canvas, doc_layer)


def _draw_shield_badge(canvas: Image.Image, s: int) -> Image.Image:
    # Bottom-right emerald circular-shield badge with clean white cutout halo
    badge = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(badge)

    cx = int(s * 0.705)
    cy = int(s * 0.695)
    radius = int(s * 0.16)
    halo = int(s * 0.028)

    # Clean white halo separates badge crisply from both white doc & blue background
    d.ellipse([cx - radius - halo, cy - radius - halo, cx + radius + halo, cy + radius + halo], fill=(248, 250, 252, 255))
    # Inner emerald circle
    d.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=(16, 185, 129, 255))

    # Crisp white checkmark centered inside badge
    stroke = max(4, int(s * 0.038))
    p1 = (cx - int(radius * 0.42), cy + int(radius * 0.04))
    p2 = (cx - int(radius * 0.10), cy + int(radius * 0.36))
    p3 = (cx + int(radius * 0.46), cy - int(radius * 0.28))
    d.line([p1, p2, p3], fill=(255, 255, 255, 255), width=stroke, joint="curve")
    cap = stroke // 2
    for px, py in (p1, p2, p3):
        d.ellipse([px - cap, py - cap, px + cap, py + cap], fill=(255, 255, 255, 255))

    return Image.alpha_composite(canvas, badge)


def build_icon() -> None:
    ss = 1024  # 4x supersampling for razor-sharp edges at all ICO sizes
    canvas = _make_background(ss)
    canvas = _draw_document(canvas, ss)
    canvas = _draw_shield_badge(canvas, ss)

    icon_256 = canvas.resize((256, 256), Image.Resampling.LANCZOS)
    icon_256.save(OUT_PNG, format="PNG")
    icon_256.save(
        OUT_ICO,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print(f"Saved ICO: {OUT_ICO} ({OUT_ICO.stat().st_size} bytes)")
    print(f"Saved PNG: {OUT_PNG} ({OUT_PNG.stat().st_size} bytes)")


if __name__ == "__main__":
    build_icon()
