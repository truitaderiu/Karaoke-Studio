"""Build a real macOS 'Karaoke Studio.app' bundle with a bespoke vinyl/wave .icns icon."""

from __future__ import annotations

import os
import plistlib
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

BASE_DIR = Path(__file__).resolve().parent.parent
APP_PATH = BASE_DIR / "Karaoke Studio.app"
VENV_PYTHON = BASE_DIR / ".venv" / "bin" / "python"
DESKTOP_SCRIPT = BASE_DIR / "desktop_app.py"
ICON_MASTER = BASE_DIR / "scripts" / "app_icon_master.png"


def _squircle_mask(size: int, exponent: float = 5.0) -> Image.Image:
    """Render an Apple HIG continuous-curvature superellipse mask (|x|^n + |y|^n <= 1) at 2x supersampling."""
    hi = size * 2
    try:
        import numpy as np

        coords = np.linspace(-1.0, 1.0, hi, dtype=np.float32)
        xx, yy = np.meshgrid(coords, coords)
        dist = np.abs(xx) ** exponent + np.abs(yy) ** exponent
        # Smooth 1-pixel anti-aliased edge around dist == 1
        alpha = np.clip((1.0 - dist) * (hi * 0.18) + 0.5, 0.0, 1.0)
        mask_hi = Image.fromarray((alpha * 255).astype(np.uint8), mode="L")
    except Exception:
        mask_hi = Image.new("L", (hi, hi), 0)
        draw = ImageDraw.Draw(mask_hi)
        draw.rounded_rectangle([0, 0, hi - 1, hi - 1], radius=int(hi * 0.2237), fill=255)
    return mask_hi.resize((size, size), Image.Resampling.LANCZOS)


def _render_master_squircle_icon(master_path: Path, size: int = 1024) -> Image.Image:
    """Composite full-bleed artwork into Apple's 824x824 macOS squircle with subtle rim highlight & Dock shadow."""
    body_size = 824
    pad_x = (size - body_size) // 2  # 100px
    pad_y = 96  # Apple optical vertical balance (slightly higher than geometric center)

    raw = Image.open(master_path).convert("RGBA")
    w, h = raw.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    art = raw.crop((left, top, left + side, top + side)).resize((body_size, body_size), Image.Resampling.LANCZOS)

    mask = _squircle_mask(body_size, exponent=5.0)

    # Subtle top-lit inner anodized rim highlight (1.5px around squircle contour)
    inner_mask = _squircle_mask(body_size - 4, exponent=5.0)
    rim_alpha = Image.new("L", (body_size, body_size), 0)
    inner_full = Image.new("L", (body_size, body_size), 0)
    inner_full.paste(inner_mask, (2, 2))
    rim_mask = Image.eval(mask, lambda v: v)
    try:
        import numpy as np

        outer_arr = np.array(mask, dtype=np.float32) / 255.0
        inner_arr = np.array(inner_full, dtype=np.float32) / 255.0
        ring = np.clip(outer_arr - inner_arr, 0.0, 1.0)
        grad_y = np.linspace(0.24, 0.06, body_size, dtype=np.float32)[:, None]
        rim_arr = (ring * grad_y * 255.0).astype(np.uint8)
        rim_alpha = Image.fromarray(rim_arr, mode="L")
    except Exception:
        rim_alpha = rim_mask.point(lambda _: 0)

    body = Image.new("RGBA", (body_size, body_size), (0, 0, 0, 0))
    body.paste(art, (0, 0), mask)
    rim_layer = Image.new("RGBA", (body_size, body_size), (255, 255, 255, 255))
    body = Image.composite(rim_layer, body, rim_alpha)

    # Apple-style subtle downward drop shadow
    shadow_alpha = mask.point(lambda v: int(v * 0.38))
    shadow_canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shadow_fill = Image.new("RGBA", (body_size, body_size), (0, 0, 0, 255))
    shadow_canvas.paste(shadow_fill, (pad_x, pad_y + 12), shadow_alpha)
    shadow_canvas = shadow_canvas.filter(ImageFilter.GaussianBlur(radius=18))

    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.alpha_composite(shadow_canvas)
    out.paste(body, (pad_x, pad_y), mask)
    return out


def _render_fallback_vinyl_icon(size: int = 1024) -> Image.Image:
    """Fallback procedural vinyl icon if scripts/app_icon_master.png is missing."""
    hi = size * 2
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = int(hi * 0.09)
    rad = int(hi * 0.21)
    draw.rounded_rectangle([pad, pad, hi - pad, hi - pad], radius=rad, fill=(28, 28, 32, 255))
    draw.rounded_rectangle(
        [pad + 6, pad + 6, hi - pad - 6, hi - pad - 6],
        radius=rad - 6,
        outline=(255, 255, 255, 28),
        width=6,
    )

    cx, cy = hi // 2, hi // 2
    for radius, alpha, width in [
        (int(hi * 0.34), 26, 5),
        (int(hi * 0.305), 18, 4),
        (int(hi * 0.27), 26, 5),
        (int(hi * 0.235), 18, 4),
    ]:
        draw.ellipse(
            [cx - radius, cy - radius, cx + radius, cy + radius],
            outline=(245, 243, 238, alpha),
            width=width,
        )

    label_r = int(hi * 0.195)
    draw.ellipse([cx - label_r, cy - label_r, cx + label_r, cy + label_r], fill=(201, 59, 47, 255))
    ring_r = int(hi * 0.165)
    draw.ellipse([cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r], outline=(245, 238, 224, 190), width=8)
    spindle_r = int(hi * 0.04)
    draw.ellipse([cx - spindle_r, cy - spindle_r, cx + spindle_r, cy + spindle_r], fill=(215, 215, 220, 255))
    hole_r = int(hi * 0.018)
    draw.ellipse([cx - hole_r, cy - hole_r, cx + hole_r, cy + hole_r], fill=(24, 24, 28, 255))
    return img.resize((size, size), Image.Resampling.LANCZOS)


def generate_app_icon(out_icns: Path) -> None:
    """Compile a crisp Retina macOS AppIcon.icns from the studio vinyl master (or procedural fallback)."""
    size = 1024
    if ICON_MASTER.exists():
        master = _render_master_squircle_icon(ICON_MASTER, size=size)
    else:
        master = _render_fallback_vinyl_icon(size=size)

    with tempfile.TemporaryDirectory() as tmp_str:
        iconset = Path(tmp_str) / "AppIcon.iconset"
        iconset.mkdir(parents=True, exist_ok=True)
        specs = [
            (16, "icon_16x16.png"),
            (32, "icon_16x16@2x.png"),
            (32, "icon_32x32.png"),
            (64, "icon_32x32@2x.png"),
            (128, "icon_128x128.png"),
            (256, "icon_128x128@2x.png"),
            (256, "icon_256x256.png"),
            (512, "icon_256x256@2x.png"),
            (512, "icon_512x512.png"),
            (1024, "icon_512x512@2x.png"),
        ]
        for px, name in specs:
            resized = master.resize((px, px), Image.Resampling.LANCZOS)
            resized.save(iconset / name, "PNG")

        out_icns.parent.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(out_icns)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0 or not out_icns.exists():
            raise RuntimeError(f"iconutil failed: {res.stderr}")


def build_bundle() -> None:
    if APP_PATH.exists():
        shutil.rmtree(APP_PATH)

    macos_dir = APP_PATH / "Contents" / "MacOS"
    res_dir = APP_PATH / "Contents" / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    generate_app_icon(res_dir / "AppIcon.icns")

    version_file = BASE_DIR / "VERSION"
    try:
        app_version = version_file.read_text(encoding="utf-8").strip() or "1.0.4"
    except Exception:
        app_version = "1.0.4"

    info = {
        "CFBundleName": "Karaoke Studio",
        "CFBundleDisplayName": "Karaoke Studio",
        "CFBundleIdentifier": "local.karaokestudio.app",
        "CFBundleVersion": app_version,
        "CFBundleShortVersionString": app_version,
        "CFBundlePackageType": "APPL",
        "CFBundleExecutable": "KaraokeStudio",
        "CFBundleIconFile": "AppIcon",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.music",
    }
    with (APP_PATH / "Contents" / "Info.plist").open("wb") as f:
        plistlib.dump(info, f)

    launcher = macos_dir / "KaraokeStudio"
    launcher.write_text(
        f"""#!/usr/bin/env bash
export PATH="{BASE_DIR / '.venv' / 'bin'}:/opt/homebrew/bin:/usr/local/bin:$PATH"
exec "{VENV_PYTHON}" "{DESKTOP_SCRIPT}" >> "$HOME/Library/Logs/KaraokeStudio.log" 2>&1
""",
        encoding="utf-8",
    )
    os.chmod(launcher, os.stat(launcher).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"BUILT: {APP_PATH}")

    import sys

    apps_target = Path("/Applications/Karaoke Studio.app")
    user_apps_target = Path.home() / "Applications" / "Karaoke Studio.app"
    if "--install-applications" in sys.argv or apps_target.exists() or user_apps_target.exists():
        # Prefer /Applications when writable; fall back to ~/Applications (no admin password needed)
        dest = apps_target if os.access("/Applications", os.W_OK) else user_apps_target
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(APP_PATH, dest)
        print(f"INSTALLED: {dest}")


if __name__ == "__main__":
    build_bundle()
