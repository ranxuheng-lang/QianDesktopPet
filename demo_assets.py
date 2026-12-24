"""Generate an original scarf-wearing rabbit from geometric primitives. rxh@2026"""
from pathlib import Path
from PIL import Image, ImageDraw


def bunny(color):
    im = Image.new("RGBA", (533, 1011))
    d = ImageDraw.Draw(im)
    ink = "#293654"
    fur = "#fff7e6"
    def oval(box, fill=fur):
        d.ellipse(box, fill, outline=ink, width=10)
    for x in (115, 286):
        oval((x, 29, x+132, 478))
        d.ellipse((x+37, 92, x+95, 398), "#fcafac")
    oval((110, 540, 425, 954))
    for x in (66, 290):
        oval((x, 871, x+170, 985))
    d.rounded_rectangle((110, 603, 427, 715), 43, color, ink, 10)
    d.rounded_rectangle((287, 661, 381, 841), 29, color, ink, 10)
    oval((35, 282, 498, 652))
    for x in (172, 361):
        d.ellipse((x-17, 445, x+17, 493), ink)
        d.ellipse((x-10, 452, x, 463), "white")
        d.ellipse((x-43, 506, x+38, 540), "#ffbdaf")
    d.polygon([(252, 497), (281, 497), (266, 512)], ink)
    for x in (230, 266):
        d.arc((x, 493, x+36, 533), 0, 180, ink, 5)
    return im


def generate(folder):
    folder.mkdir(parents=True, exist_ok=True)
    def save(im, name):
        path = folder / name
        if not path.exists():
            im.save(path)
    blue = bunny("#77cdd8")
    for name in ("pet.png", "pet_from_vector.png"):
        save(blue, name)
    save(bunny("#849fea"), "qian_winter.png")
    icon = Image.new("RGBA", (512, 512))
    icon.alpha_composite(blue.resize((268, 508)), (122, 2))
    save(icon, "pet.ico")
    seasons = Image.new("RGBA", (1536, 1011))
    for x, width, color in [(0,524,"#ffa4b6"),(524,490,"#81ddba"),(1014,522,"#ffb361")]:
        seasons.alpha_composite(bunny(color).resize((width,1011)), (x,0))
    save(seasons, "season40.png")
    room = Image.new("RGB", (720,480), "#f4e5cd")
    d = ImageDraw.Draw(room)
    d.rounded_rectangle((400,38,654,304), 35, "#a0cddb", "#8d6962", 12)
    d.ellipse((535,77,612,154), "#fff1a7")
    d.line((527,40,527,301), "#8d6962", 8)
    d.line((402,175,650,175), "#8d6962", 8)
    d.rectangle((0,350,720,480), "#c19378")
    d.ellipse((125,375,590,463), "#ffdbbc")
    save(room, "home40.png")


if __name__ == "__main__":
    generate(Path(__file__).parent / "assets")

