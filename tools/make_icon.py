from PIL import Image, ImageDraw
S = 1024
img = Image.new("RGB", (S, S))
px = img.load()
top, bot = (18, 32, 64), (0, 150, 160)
for y in range(S):
    t = y / (S - 1)
    c = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3))
    for x in range(S):
        px[x, y] = c
d = ImageDraw.Draw(img)
W = (255, 255, 255)
# glasses
lw = 46
cy = 560
d.rounded_rectangle([150, cy - 130, 450, cy + 130], radius=110, outline=W, width=lw)
d.rounded_rectangle([574, cy - 130, 874, cy + 130], radius=110, outline=W, width=lw)
d.arc([430, cy - 110, 594, cy + 40], start=200, end=340, fill=W, width=lw)  # bridge
d.line([150, cy - 60, 70, cy - 100], fill=W, width=lw)   # temples
d.line([874, cy - 60, 954, cy - 100], fill=W, width=lw)
# signal arcs above (bridge / stream)
for r, w in [(90, 34), (165, 34), (240, 34)]:
    d.arc([512 - r, 330 - r, 512 + r, 330 + r], start=225, end=315, fill=(120, 240, 230), width=w)
d.ellipse([512 - 28, 330 - 28, 512 + 28, 330 + 28], fill=(120, 240, 230))
img.save("App/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png")

