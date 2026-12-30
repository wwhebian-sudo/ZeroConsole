from PIL import Image, ImageDraw
import os

os.makedirs("share/images", exist_ok=True)
img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# Rounded dark slate body
d.rounded_rectangle((4, 4, 60, 60), radius=12, fill=(19, 25, 35, 255), outline=(88, 166, 255, 255), width=2)
# RJ45-style console port accent top
d.rectangle((20, 12, 44, 24), fill=(26, 95, 168, 255))
d.rectangle((24, 15, 26, 21), fill=(255, 210, 90, 255))
d.rectangle((29, 15, 31, 21), fill=(255, 210, 90, 255))
d.rectangle((34, 15, 36, 21), fill=(255, 210, 90, 255))
d.rectangle((39, 15, 41, 21), fill=(255, 210, 90, 255))
# Prompt ">_"
d.line((16, 34, 26, 41), fill=(63, 185, 80, 255), width=4)
d.line((26, 41, 16, 48), fill=(63, 185, 80, 255), width=4)
d.line((31, 48, 46, 48), fill=(230, 237, 243, 255), width=4)

img.save("share/images/zeroconsole.png")
print("Icon created: share/images/zeroconsole.png")
