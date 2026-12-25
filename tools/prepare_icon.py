"""Convert the application logo to Windows (.ico) and macOS (.icns) icons."""

from pathlib import Path

from PIL import Image


def main():
    assets = Path(__file__).resolve().parents[1] / "src" / "ui" / "assets"
    ico_target = assets / "app.ico"
    icns_target = assets / "app.icns"
    with Image.open(assets / "logo.png") as image:
        rgba = image.convert("RGBA")
        rgba.save(
            ico_target,
            format="ICO",
            sizes=[(size, size) for size in (16, 24, 32, 48, 64, 128, 256)],
        )
        # macOS ICNS supports standard Retina/non-Retina icon sizes up to 512/1024.
        icns_sizes = [(size, size) for size in (16, 32, 64, 128, 256, 512) if size <= min(rgba.size)]
        if icns_sizes:
            rgba.save(icns_target, format="ICNS", sizes=icns_sizes)
        else:
            rgba.save(icns_target, format="ICNS")
    print(f"Prepared {ico_target.name} and {icns_target.name}")


if __name__ == "__main__":
    main()
