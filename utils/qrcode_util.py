"""UPI QR code generation for plan payments.

Builds a standard UPI deep link (upi://pay?pa=<id>&pn=<name>&am=<amount>&cu=INR&tn=<note>)
and renders it as a QR PNG. Works with Fampay / Google Pay / PhonePe / any UPI app
that scans upi:// links.
"""
from io import BytesIO
from urllib.parse import quote

import qrcode
from PIL import Image, ImageDraw, ImageFont


def upi_deep_link(upi_id: str, amount: float | None = None, name: str | None = None, note: str | None = None) -> str:
    parts = [
        ("pa", upi_id),
        ("pn", name or upi_id),
        ("cu", "INR"),
    ]
    if amount is not None and float(amount) > 0:
        parts.append(("am", f"{float(amount):.2f}".rstrip("0").rstrip(".")))
    if note:
        parts.append(("tn", note))
    qs = "&".join(f"{k}={quote(str(v))}" for k, v in parts)
    return f"upi://pay?{qs}"


def upi_qr_bytes(upi_id: str, amount: float | None = None, name: str | None = None,
                 note: str | None = None, size_px: int = 300) -> BytesIO:
    url = upi_deep_link(upi_id, amount=amount, name=name, note=note)
    qr = qrcode.QRCode(box_size=10, border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color="black", back_color="white")

    # Render a tight PNG with a small branded footer strip so it looks intentional
    canvas = Image.new("RGB", (size_px, size_px + 46), "white")
    qr_img = qr_img.resize((size_px - 32, size_px - 32))
    canvas.paste(qr_img, (16, 16))

    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 15)
    except Exception:
        try:
            font = ImageFont.truetype("DejaVuSans-Bold.ttf", 15)
        except Exception:
            font = ImageFont.load_default()
    label = f"UPI  {upi_id}"
    if amount is not None and float(amount) > 0:
        amt = f"₹{float(amount):.2f}".rstrip("0").rstrip(".")
        label = f"UPI  {upi_id}   {amt}"
    text_w = draw.textlength(label, font=font)
    draw.text(((size_px - text_w) // 2, size_px + 10), label, fill="#1e293b", font=font)

    buf = BytesIO()
    canvas.save(buf, "PNG")
    buf.seek(0)
    return buf
