"""
Generate YouTube channel branding (avatar + banner + watermark).

Uses Gemini Imagen 4 for the visual composition, then overlays clean Cyrillic
text via PIL (since image models still butcher Cyrillic).

Usage:
    python scripts/generate_branding.py "AI Devshorts" --tagline "Код за 30 секунд"
    python scripts/generate_branding.py "AI Devshorts" --style dark-neon
    python scripts/generate_branding.py --list-styles

Output:
    output/branding/avatar.png    1080x1080
    output/branding/banner.png    2560x1440 (safe area centered)
    output/branding/watermark.png 150x150 transparent
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont, ImageFilter

from config import settings


OUT_DIR = ROOT / "output" / "branding"


STYLES = {
    "dark-neon": {
        "banner_prompt": (
            "Ultra-modern minimal abstract background for a tech YouTube channel banner. "
            "Deep navy black, subtle code grid pattern, vivid neon magenta and cyan light streaks, "
            "soft glowing nodes connected with thin lines, 3D depth, premium feel, no text, "
            "centered composition with clean negative space in the middle, cinematic."
        ),
        "avatar_prompt": (
            "Square minimal logo background for an AI coding channel. "
            "Deep navy black with vivid neon magenta to cyan radial gradient, "
            "subtle floating geometric circuit shapes, glowing center, "
            "premium tech aesthetic, no text, no letters."
        ),
        "fg": (255, 255, 255),
        "accent": (236, 72, 153),  # fuchsia-500
        "accent2": (34, 211, 238),  # cyan-400
    },
    "light-minimal": {
        "banner_prompt": (
            "Minimal clean banner background, off-white with subtle pastel gradient, "
            "geometric thin black lines forming a code-like pattern in soft contrast, "
            "no text, premium editorial feel, large clean center area."
        ),
        "avatar_prompt": (
            "Square minimal background, off-white with pastel pink-blue gradient, "
            "single thin black geometric mark, premium editorial feel, no text."
        ),
        "fg": (24, 24, 27),
        "accent": (236, 72, 153),
        "accent2": (59, 130, 246),
    },
    "synthwave": {
        "banner_prompt": (
            "Synthwave aesthetic banner background: dark purple sky with horizon glow, "
            "thin neon pink-cyan grid receding to vanishing point, distant geometric mountain silhouettes, "
            "no text, retro 80s tech, cinematic, leave clean space in the upper center."
        ),
        "avatar_prompt": (
            "Square synthwave background: dark purple to magenta gradient, "
            "thin neon grid, glowing horizon, no text, retro 80s tech."
        ),
        "fg": (255, 255, 255),
        "accent": (236, 72, 153),
        "accent2": (139, 92, 246),
    },
}


# ---------- Gemini image generation ----------

def _gen_image(prompt: str, aspect: str, out: Path) -> bool:
    """Try Imagen 4 first, fall back to gemini-2.5-flash-image."""
    try:
        from google import genai
        from google.genai import types
    except Exception as e:
        print(f"  google-genai not installed ({e})")
        return False

    api_key = (getattr(settings, "GEMINI_API_KEY", "") or "").strip()
    if not api_key:
        print("  No GEMINI_API_KEY in .env")
        return False

    client = genai.Client(api_key=api_key)

    # 1) Imagen 4 (best quality)
    try:
        resp = client.models.generate_images(
            model="imagen-4.0-generate-001",
            prompt=prompt,
            config=types.GenerateImagesConfig(
                number_of_images=1,
                aspect_ratio=aspect,
                person_generation="dont_allow",
            ),
        )
        for gi in resp.generated_images:
            gi.image.save(str(out))
            print(f"  imagen-4 -> {out.name}")
            return True
    except Exception as e:
        print(f"  imagen-4 failed: {type(e).__name__}: {str(e)[:120]}")

    # 2) Fallback: gemini-2.5-flash-image (nano-banana)
    try:
        resp = client.models.generate_content(
            model="gemini-2.5-flash-image",
            contents=prompt,
        )
        for part in resp.candidates[0].content.parts:
            data = getattr(getattr(part, "inline_data", None), "data", None)
            if data:
                out.write_bytes(data)
                print(f"  gemini-2.5-flash-image -> {out.name}")
                return True
    except Exception as e:
        print(f"  gemini-2.5-flash-image failed: {type(e).__name__}: {str(e)[:120]}")

    return False


# ---------- Procedural background ----------

def _procedural_bg(W: int, H: int, style: dict) -> Image.Image:
    """Pure-PIL fallback: dark base + radial neon glow + perspective grid + nodes.

    Looks decent for tech channels even without AI assistance.
    """
    import random as _rnd

    accent = style["accent"]
    accent2 = style["accent2"]

    # 1) Dark base.
    base_color = (10, 12, 24) if accent == (236, 72, 153) else (245, 245, 248)
    img = Image.new("RGB", (W, H), base_color)

    # 2) Two radial glows blended (fuchsia and cyan) — vivid neon look.
    glow_layer = Image.new("RGB", (W, H), base_color)
    for color, cx, cy, radius in (
        (accent, int(W * 0.30), int(H * 0.55), int(W * 0.55)),
        (accent2, int(W * 0.78), int(H * 0.40), int(W * 0.50)),
    ):
        # Gradient via Pillow radial. We blit a small canvas and resize.
        small = max(W, H) // 4
        gimg = Image.new("RGB", (small, small), base_color)
        gd = ImageDraw.Draw(gimg)
        cx_s, cy_s = small // 2, small // 2
        max_r = small // 2
        steps = 60
        for i in range(steps, 0, -1):
            r = int(max_r * (i / steps))
            t = 1 - (i / steps) ** 2  # ease
            cr = int(base_color[0] + (color[0] - base_color[0]) * t * 0.65)
            cg = int(base_color[1] + (color[1] - base_color[1]) * t * 0.65)
            cb = int(base_color[2] + (color[2] - base_color[2]) * t * 0.65)
            gd.ellipse([cx_s - r, cy_s - r, cx_s + r, cy_s + r], fill=(cr, cg, cb))
        gimg = gimg.resize((W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(60))

        # Place each glow with offset by re-cropping a window.
        # Simpler: paste at full size and blend.
        glow_layer = Image.blend(glow_layer, gimg, 0.55)

    img = Image.blend(img, glow_layer, 0.85)

    # 3) Perspective grid lines (vanish toward upper center).
    grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    vx, vy = W // 2, int(H * 0.42)
    grid_color = accent + (60,)
    # Radiating lines from horizon.
    for i in range(-16, 17):
        x_end = W // 2 + int(i * W * 0.12)
        gd.line([(vx, vy), (x_end, H + 60)], fill=grid_color, width=2)
    # Horizontal "depth" lines.
    for i, y_frac in enumerate([0.55, 0.62, 0.71, 0.82, 0.95]):
        y = int(H * y_frac)
        alpha = int(120 - i * 18)
        gd.line([(0, y), (W, y)], fill=accent2 + (alpha,), width=2)
    grid = grid.filter(ImageFilter.GaussianBlur(1.2))
    img = img.convert("RGBA")
    img.alpha_composite(grid)

    # 4) Glowing nodes (small bright dots).
    _rnd.seed(42)
    nodes = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    nd = ImageDraw.Draw(nodes)
    for _ in range(28):
        x = _rnd.randint(40, W - 40)
        y = _rnd.randint(40, int(H * 0.85))
        r = _rnd.randint(3, 7)
        c = accent if _rnd.random() < 0.5 else accent2
        nd.ellipse([x - r, y - r, x + r, y + r], fill=c + (255,))
    nodes_glow = nodes.filter(ImageFilter.GaussianBlur(8))
    img.alpha_composite(nodes_glow)
    img.alpha_composite(nodes)

    # 5) Subtle vertical vignette so center text reads.
    vign = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    vd = ImageDraw.Draw(vign)
    vd.rectangle([0, 0, W, H], fill=(0, 0, 0, 0))
    vd.rectangle([0, int(H * 0.30), W, int(H * 0.70)], fill=(0, 0, 0, 70))
    vign = vign.filter(ImageFilter.GaussianBlur(80))
    img.alpha_composite(vign)

    return img.convert("RGB")


# ---------- Text overlay ----------

def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    candidates = ["arialbd.ttf", "calibrib.ttf", "segoeuib.ttf", "arial.ttf"] if bold \
        else ["arial.ttf", "segoeui.ttf", "calibri.ttf"]
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _draw_glow_text(img: Image.Image, xy, text: str, font, fg, glow):
    """Soft glow + crisp text."""
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.text(xy, text, font=font, fill=glow + (170,))
    layer = layer.filter(ImageFilter.GaussianBlur(8))
    img.alpha_composite(layer)
    d2 = ImageDraw.Draw(img)
    # outline
    for dx in (-2, 2):
        for dy in (-2, 2):
            d2.text((xy[0] + dx, xy[1] + dy), text, font=font, fill=(0, 0, 0, 180))
    d2.text(xy, text, font=font, fill=fg + (255,))


def _shrink_to_fit(text: str, start: int, max_w: int, bold=True) -> ImageFont.FreeTypeFont:
    size = start
    while size >= 28:
        f = _font(size, bold=bold)
        bbox = f.getbbox(text)
        if bbox[2] - bbox[0] <= max_w:
            return f
        size -= 6
    return _font(28, bold=bold)


# ---------- Composition ----------

def make_banner(name: str, tagline: str, style: dict, bg_path: Path, out: Path):
    W, H = 2560, 1440
    SAFE_W, SAFE_H = 1235, 338
    img = Image.open(bg_path).convert("RGBA").resize((W, H), Image.LANCZOS)

    # Darken center band a bit so text is readable.
    band = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    bd = ImageDraw.Draw(band)
    cy = H // 2
    bd.rectangle([0, cy - 240, W, cy + 240], fill=(0, 0, 0, 90))
    band = band.filter(ImageFilter.GaussianBlur(50))
    img.alpha_composite(band)

    # Title.
    title_font = _shrink_to_fit(name, 220, SAFE_W - 80, bold=True)
    bbox = title_font.getbbox(name)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    tx = (W - tw) // 2
    ty = cy - th
    _draw_glow_text(img, (tx, ty), name, title_font, style["fg"], style["accent"])

    # Tagline.
    if tagline:
        sub_font = _shrink_to_fit(tagline, 90, SAFE_W - 60, bold=False)
        sbbox = sub_font.getbbox(tagline)
        sw, sh = sbbox[2] - sbbox[0], sbbox[3] - sbbox[1]
        sx = (W - sw) // 2
        sy = ty + th + 30
        d = ImageDraw.Draw(img)
        for dx in (-1, 1):
            d.text((sx + dx, sy), tagline, font=sub_font, fill=(0, 0, 0, 200))
        d.text((sx, sy), tagline, font=sub_font, fill=style["accent2"] + (255,))

    img.convert("RGB").save(out, "PNG")
    print(f"  banner saved -> {out}")


def make_avatar(name: str, style: dict, bg_path: Path, out: Path):
    SIZE = 1080
    img = Image.open(bg_path).convert("RGBA").resize((SIZE, SIZE), Image.LANCZOS)

    # Ring.
    ring = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    rd.ellipse([20, 20, SIZE - 20, SIZE - 20], outline=style["accent"] + (255,), width=14)
    img.alpha_composite(ring)

    # Compact letters (1–3) in center.
    initials = "".join([w[0] for w in name.split()[:2]]).upper()[:3] or name[:2].upper()
    f = _shrink_to_fit(initials, 520, SIZE - 220, bold=True)
    bbox = f.getbbox(initials)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (SIZE - tw) // 2 - bbox[0]
    y = (SIZE - th) // 2 - bbox[1]
    _draw_glow_text(img, (x, y), initials, f, style["fg"], style["accent2"])

    # Crop to circle for preview (YouTube auto-crops; we save square).
    img.convert("RGB").save(out, "PNG")
    print(f"  avatar saved -> {out}")


def make_watermark(name: str, style: dict, out: Path, raw_path: Path | None = None):
    SIZE = 300
    # If a raw AI-generated watermark exists, use it directly (assumed transparent PNG).
    if raw_path and raw_path.exists():
        img = Image.open(raw_path).convert("RGBA")
        # Scale to SIZE keeping aspect ratio.
        img.thumbnail((SIZE, SIZE), Image.LANCZOS)
        canvas = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
        x = (SIZE - img.width) // 2
        y = (SIZE - img.height) // 2
        canvas.paste(img, (x, y), img)
        canvas.save(out, "PNG")
        print(f"  watermark (from raw) saved -> {out}")
        return

    # Fallback: programmatic monogram on transparent canvas.
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    initials = "".join([w[0] for w in name.split()[:2]]).upper()[:2] or name[:2].upper()
    f = _shrink_to_fit(initials, 200, SIZE - 50, bold=True)
    bbox = f.getbbox(initials)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (SIZE - tw) // 2 - bbox[0]
    y = (SIZE - th) // 2 - bbox[1]
    d.ellipse([15, 15, SIZE - 15, SIZE - 15], fill=(20, 20, 30, 220),
              outline=style["accent"] + (255,), width=6)
    d.text((x, y), initials, font=f, fill=style["fg"] + (255,))
    img.save(out, "PNG")
    print(f"  watermark saved -> {out}")


# ---------- Main ----------

def main():
    p = argparse.ArgumentParser()
    p.add_argument("name", nargs="?", help="Channel name")
    p.add_argument("--tagline", default="", help="Optional tagline below the name")
    p.add_argument("--style", default="dark-neon", choices=list(STYLES.keys()))
    p.add_argument("--list-styles", action="store_true")
    p.add_argument("--skip-ai", action="store_true",
                   help="Use last generated raw images and just re-render text")
    args = p.parse_args()

    if args.list_styles:
        for k, v in STYLES.items():
            print(f"  {k}")
        return

    if not args.name:
        print("Usage: python scripts/generate_branding.py \"Channel Name\" [--tagline \"...\"] [--style ...]")
        sys.exit(1)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    style = STYLES[args.style]

    banner_bg = OUT_DIR / f"_raw_banner_{args.style}.png"
    avatar_bg = OUT_DIR / f"_raw_avatar_{args.style}.png"

    if not args.skip_ai or not banner_bg.exists():
        print("Generating banner background via Gemini...")
        if not _gen_image(style["banner_prompt"], "16:9", banner_bg):
            print("  AI failed; rendering procedural fallback")
            _procedural_bg(2560, 1440, style).save(banner_bg)

    if not args.skip_ai or not avatar_bg.exists():
        print("Generating avatar background via Gemini...")
        if not _gen_image(style["avatar_prompt"], "1:1", avatar_bg):
            print("  AI failed; rendering procedural fallback")
            _procedural_bg(1080, 1080, style).save(avatar_bg)

    print("Composing final assets...")
    make_banner(args.name, args.tagline, style, banner_bg, OUT_DIR / "banner.png")
    make_avatar(args.name, style, avatar_bg, OUT_DIR / "avatar.png")
    wm_raw = OUT_DIR / f"_raw_watermark_{args.style}.png"
    make_watermark(args.name, style, OUT_DIR / "watermark.png",
                   raw_path=wm_raw if wm_raw.exists() else None)
    print(f"\nAll set. Files in: {OUT_DIR}")
    print("Upload to YouTube Studio → Customization → Branding tab.")


if __name__ == "__main__":
    main()
