"""Build a real macOS 'Karaoke Studio.app' bundle with a bespoke vinyl/wave .icns icon."""

from __future__ import annotations

import os
import plistlib
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

BASE_DIR = Path(__file__).resolve().parent.parent
APP_PATH = BASE_DIR / "Karaoke Studio.app"
VENV_PYTHON = BASE_DIR / ".venv" / "bin" / "python"
DESKTOP_SCRIPT = BASE_DIR / "desktop_app.py"


def generate_app_icon(out_icns: Path) -> None:
    """Render a crisp 1024x1024 macOS rounded-squircle vinyl + acoustic wave icon (no generic AI mic/sparkles)."""
    size = 1024
    # Render at 2x for smooth anti-aliasing
    hi = size * 2
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer macOS squircle padding (~9% inset)
    pad = int(hi * 0.09)
    rad = int(hi * 0.21)
    box = [pad, pad, hi - pad, hi - pad]
    draw.rounded_rectangle(box, radius=rad, fill=(28, 28, 32, 255))

    # Subtle inner border highlight
    draw.rounded_rectangle(
        [pad + 6, pad + 6, hi - pad - 6, hi - pad - 6],
        radius=rad - 6,
        outline=(255, 255, 255, 28),
        width=6,
    )

    # Concentric vinyl grooves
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

    # Warm terracotta-coral label disk centerpiece
    label_r = int(hi * 0.195)
    draw.ellipse(
        [cx - label_r, cy - label_r, cx + label_r, cy + label_r],
        fill=(201, 59, 47, 255),
    )

    # Minimalist crisp ivory acoustic wave bars inside the vinyl label
    bars = [
        (-150, 74),
        (-75, 138),
        (0, 192),
        (75, 128),
        (150, 68),
    ]
    bar_w = 34
    for dx, h_total in bars:
        x0 = cx + dx - bar_w // 2
        x1 = cx + dx + bar_w // 2
        y0 = cy - h_total // 2
        y1 = cy + h_total // 2
        draw.rounded_rectangle([x0, y0, x1, y1], radius=bar_w // 2, fill=(248, 244, 238, 255))

    master = img.resize((size, size), Image.Resampling.LANCZOS)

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
