"""Generate application icon assets (favicon.ico and Inno Setup wizard images).

Development-only helper. Run from the project root:

    python tools/generate_icons.py

Requires Pillow (installed transitively via reportlab). CI does not run this
script; the generated assets under app/static are committed.
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
GLYPH_PATH = ROOT / "assets" / "icon-glyph.png"
STATIC_DIR = ROOT / "app" / "static"

PLATE_COLOR = (255, 255, 255, 255)
GLYPH_RATIO = 0.78
CORNER_RADIUS_RATIO = 0.18
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)

WIZARD_SIZE = (164, 314)
WIZARD_SMALL_SIZE = (55, 55)
WIZARD_ICON_SIZE = 112
WIZARD_SMALL_ICON_SIZE = 40
WIZARD_BG = (248, 249, 250)
WIZARD_TEXT_COLOR = (73, 80, 87)
APP_NAME = "停车费管理系统"

FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
)


def load_font(size):
    """Load a CJK-capable font, falling back to Pillow's default bitmap font."""
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def render_icon(size):
    """Render a white rounded plate with the glyph centered at GLYPH_RATIO."""
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    radius = max(1, round(size * CORNER_RADIUS_RATIO))
    ImageDraw.Draw(icon).rounded_rectangle(
        (0, 0, size - 1, size - 1), radius=radius, fill=PLATE_COLOR
    )

    glyph = Image.open(GLYPH_PATH).convert("RGBA")
    max_side = max(1, round(size * GLYPH_RATIO))
    scale = min(max_side / glyph.width, max_side / glyph.height)
    glyph = glyph.resize(
        (max(1, round(glyph.width * scale)), max(1, round(glyph.height * scale))),
        Image.LANCZOS,
    )
    icon.alpha_composite(
        glyph, ((size - glyph.width) // 2, (size - glyph.height) // 2)
    )
    return icon


def build_favicon():
    frames = {size: render_icon(size) for size in ICO_SIZES}
    largest_size = max(ICO_SIZES)
    frames[largest_size].save(
        STATIC_DIR / "favicon.ico",
        format="ICO",
        bitmap_format="bmp",
        sizes=[(size, size) for size in ICO_SIZES],
        append_images=[frames[size] for size in ICO_SIZES if size != largest_size],
    )


def build_wizard_image():
    canvas = Image.new("RGB", WIZARD_SIZE, WIZARD_BG)
    icon = render_icon(WIZARD_ICON_SIZE)
    icon_x = (WIZARD_SIZE[0] - WIZARD_ICON_SIZE) // 2
    canvas.paste(icon, (icon_x, 92), icon)

    font = load_font(15)
    text_box = ImageDraw.Draw(canvas).textbbox((0, 0), APP_NAME, font=font)
    text_x = (WIZARD_SIZE[0] - (text_box[2] - text_box[0])) // 2
    ImageDraw.Draw(canvas).text(
        (text_x, 232), APP_NAME, font=font, fill=WIZARD_TEXT_COLOR
    )
    canvas.save(STATIC_DIR / "wizard-image.bmp")


def build_wizard_small():
    canvas = Image.new("RGB", WIZARD_SMALL_SIZE, (255, 255, 255))
    icon = render_icon(WIZARD_SMALL_ICON_SIZE)
    offset = (WIZARD_SMALL_SIZE[0] - WIZARD_SMALL_ICON_SIZE) // 2
    canvas.paste(icon, (offset, offset), icon)
    canvas.save(STATIC_DIR / "wizard-small.bmp")


def main():
    build_favicon()
    build_wizard_image()
    build_wizard_small()
    print(f"Icons generated in {STATIC_DIR}")


if __name__ == "__main__":
    main()
