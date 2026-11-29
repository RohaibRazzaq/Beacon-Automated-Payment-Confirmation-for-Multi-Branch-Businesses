"""Pure-Python QR SVG rendering helper with zero external network dependencies."""

import segno


def render_qr_svg_inline(payload: str, scale: int = 7) -> str:
    """Render a high-contrast QR code SVG with a 4-module quiet zone."""
    qr = segno.make(payload, error="m")
    return qr.svg_inline(scale=scale, border=4, dark="#000000", light="#ffffff")
