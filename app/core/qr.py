"""Pure-Python QR SVG rendering helper with zero external network dependencies."""

import segno


def render_qr_svg_inline(payload: str, scale: int = 6) -> str:
    """Render a QR code payload as an inline SVG markup string."""
    qr = segno.make(payload, error="m")
    return qr.svg_inline(scale=scale, border=2, dark="#142133", light="#ffffff")
