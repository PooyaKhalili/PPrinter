"""Generate a crisp, modern multi-resolution icon for PPrinter."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT_DIR = Path(r"G:\My Drive\Shared WorkSpace\ManualPdfPrinter")
SIZE = 512


def make_gradient_bg(size: int) -> Image.Image:
    """Create a smooth diagonal gradient rounded square background."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    draw = ImageDraw.Draw(grad)
    # Royal blue (#1d4ed8) -> deep teal (#0891b2) -> emerald accent (#0f766e)
    for y in range(size):
        t = y / (size - 1)
        r = int(22 + (14 - 22) * t)
        g = int(78 + (165 - 78) * t)
        b = int(216 + (164 - 216) * t)
        draw.line([(0, y), (size, y)], fill=(r, g, b, 255))

    mask = Image.new("L", (size, size), 0)
    m_draw = ImageDraw.Draw(mask)
    pad = 20
    m_draw.rounded_rectangle([pad, pad, size - pad, size - pad], radius=104, fill=255)
    img.paste(grad, (0, 0), mask)

    # Subtle inner border highlight
    b_draw = ImageDraw.Draw(img)
    b_draw.rounded_rectangle(
        [pad + 3, pad + 3, size - pad - 3, size - pad - 3],
        radius=101,
        outline=(255, 255, 255, 70),
        width=6,
    )
    return img


def build_pprinter_icon() -> None:
    img = make_gradient_bg(SIZE)
    draw = ImageDraw.Draw(img)

    # Top paper sheet going into printer
    draw.rounded_rectangle([148, 86, 364, 210], radius=18, fill=(241, 245, 249, 255))
    # Subtle fold / header bar on top paper
    draw.rounded_rectangle([176, 114, 300, 128], radius=7, fill=(59, 130, 246, 200))
    draw.rounded_rectangle([176, 142, 336, 154], radius=6, fill=(148, 163, 184, 180))

    # Printer shadow
    draw.rounded_rectangle([84, 188, 428, 356], radius=46, fill=(10, 30, 60, 75))

    # Main printer body (crisp white)
    draw.rounded_rectangle([80, 176, 432, 342], radius=44, fill=(255, 255, 255, 255))
    # Front panel band
    draw.rounded_rectangle([80, 260, 432, 342], radius=44, fill=(226, 232, 240, 255))
    draw.rectangle([80, 260, 432, 294], fill=(226, 232, 240, 255))

    # Status LED (emerald green)
    draw.ellipse([362, 206, 396, 240], fill=(16, 185, 129, 255))
    draw.ellipse([371, 215, 387, 231], fill=(167, 243, 208, 255))

    # Output slot
    draw.rounded_rectangle([130, 292, 382, 316], radius=10, fill=(30, 41, 59, 255))

    # Emerging printed sheet with bold "P" badge
    draw.rounded_rectangle([144, 302, 368, 444], radius=22, fill=(255, 255, 255, 255))
    draw.rounded_rectangle(
        [144, 302, 368, 444],
        radius=22,
        outline=(15, 118, 110, 110),
        width=5,
    )

    # Stylized "P" letter drawn cleanly with bold geometric shapes (always crisp)
    px, py = 216, 326
    accent = (15, 118, 110, 255)
    # Stem
    draw.rounded_rectangle([px, py, px + 26, py + 94], radius=10, fill=accent)
    # Bowl (outer - inner hole)
    draw.rounded_rectangle([px, py, px + 84, py + 58], radius=26, fill=accent)
    draw.rounded_rectangle([px + 26, py + 18, px + 60, py + 40], radius=10, fill=(255, 255, 255, 255))

    # Save PNG preview and multi-size ICO
    png_path = OUT_DIR / "pprinter.png"
    ico_path = OUT_DIR / "pprinter.ico"
    img.save(png_path, format="PNG")
    img.save(
        ico_path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print("Generated:", png_path, "and", ico_path)


if __name__ == "__main__":
    build_pprinter_icon()
