"""Draw CapCutHelper's icon (timeline bars + playhead + pointer) and build AppIcon.icns with iconutil."""
import shutil, subprocess, sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

S = 1024 * 4  # supersampled, scaled down at the end
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
# background: macOS-style rounded square (824/1024 of the canvas) with a vertical navy -> blue gradient
pad, side = int(S * 100 / 1024), int(S * 824 / 1024)
grad = Image.new("RGBA", (side, side))
gd = ImageDraw.Draw(grad)
top, bot = (12, 30, 62), (8, 92, 196)
for y in range(side):
    t = y / (side - 1)
    gd.line([(0, y), (side, y)], fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)) + (255,))
mask = Image.new("L", (side, side), 0)
ImageDraw.Draw(mask).rounded_rectangle([0, 0, side - 1, side - 1], radius=int(side * 0.225), fill=255)
shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(shadow).rounded_rectangle([pad, pad + S * 0.012, pad + side, pad + side + S * 0.012],
                                         radius=int(side * 0.225), fill=(0, 0, 0, 110))
img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(S * 0.012)))
img.paste(grad, (pad, pad), mask)
d = ImageDraw.Draw(img)
u = side / 100  # 1 unit = 1 % of the tile
x0, y0 = pad, pad
def R(x1, y1, x2, y2, r, fill):
    d.rounded_rectangle([x0 + x1 * u, y0 + y1 * u, x0 + x2 * u, y0 + y2 * u], radius=r * u, fill=fill)
# three timeline tracks (clips)
R(14, 30, 52, 40, 3, (255, 255, 255, 255)); R(55, 30, 84, 40, 3, (255, 255, 255, 170))
R(14, 46, 36, 56, 3, (255, 255, 255, 170)); R(39, 46, 74, 56, 3, (255, 255, 255, 255))
R(14, 62, 62, 72, 3, (255, 255, 255, 200))
# playhead
R(46.5, 20, 49.5, 80, 1.5, (255, 204, 0, 255))
d.polygon([(x0 + 42 * u, y0 + 17 * u), (x0 + 54 * u, y0 + 17 * u), (x0 + 48 * u, y0 + 24 * u)], fill=(255, 204, 0, 255))
# pointer arrow (bottom right), white with navy outline
ax, ay = 64, 58
pts = [(0, 0), (0, 27), (7, 20.5), (11.5, 30), (16, 28), (11.5, 18.5), (20.5, 18.5)]
poly = [(x0 + (ax + px) * u, y0 + (ay + py) * u) for px, py in pts]
d.line(poly + [poly[0]], fill=(10, 30, 70, 255), width=int(3.2 * u), joint="curve")
d.polygon(poly, fill=(255, 255, 255, 255))
icon = img.resize((1024, 1024), Image.LANCZOS)
out = Path(sys.argv[1])
icon.save(out / "icon_1024.png")
iconset = out / "AppIcon.iconset"
shutil.rmtree(iconset, ignore_errors=True); iconset.mkdir()
for size in (16, 32, 128, 256, 512):
    icon.resize((size, size), Image.LANCZOS).save(iconset / f"icon_{size}x{size}.png")
    icon.resize((size * 2, size * 2), Image.LANCZOS).save(iconset / f"icon_{size}x{size}@2x.png")
subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out / "AppIcon.icns")], check=True)
shutil.rmtree(iconset)
print("ok", out / "AppIcon.icns")
