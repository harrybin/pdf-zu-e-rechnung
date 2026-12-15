"""Generate the application icon and matching translucent preview relief."""

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

ASSETS = Path(__file__).resolve().parents[1] / "src" / "e_rechnung"
SCALE = 4


def main() -> None:
    image = Image.new("RGBA", (256 * SCALE, 256 * SCALE))
    draw = ImageDraw.Draw(image)

    def rect(box: tuple[int, int, int, int], fill: str, radius: int = 0) -> None:
        draw.rounded_rectangle(tuple(value * SCALE for value in box),
                               radius=radius * SCALE, fill=fill)

    def polygon(points: list[tuple[int, int]], fill: str) -> None:
        draw.polygon([(x * SCALE, y * SCALE) for x, y in points], fill=fill)

    rect((5, 5, 251, 251), "#17386e", 52)
    rect((9, 9, 247, 247), "#1c4784", 48)
    polygon([(57, 35), (156, 35), (198, 77), (198, 207), (57, 207)], "#ffffff")
    polygon([(156, 35), (156, 77), (198, 77)], "#cbdcf1")
    rect((77, 91, 166, 99), "#6484ab", 3)
    rect((77, 110, 150, 118), "#6484ab", 3)
    rect((77, 129, 137, 137), "#6484ab", 3)
    rect((77, 153, 123, 161), "#9aafc9", 3)
    draw.ellipse((130 * SCALE, 143 * SCALE, 227 * SCALE, 240 * SCALE), fill="#ffffff")
    draw.ellipse((135 * SCALE, 148 * SCALE, 222 * SCALE, 235 * SCALE), fill="#008c7a")
    draw.line([(157 * SCALE, 192 * SCALE), (174 * SCALE, 208 * SCALE),
               (202 * SCALE, 176 * SCALE)], fill="#ffffff", width=9 * SCALE, joint="curve")
    image = image.resize((256, 256), Image.Resampling.LANCZOS)
    image.save(ASSETS / "app-icon.png")
    image.save(ASSETS / "app-icon.ico", sizes=[
        (16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64),
        (128, 128), (256, 256),
    ])

    edges = ImageOps.grayscale(image).filter(ImageFilter.FIND_EDGES)
    edges.paste(0, (0, 0, 30, 256))
    edges.paste(0, (226, 0, 256, 256))
    edges.paste(0, (0, 0, 256, 30))
    edges.paste(0, (0, 226, 256, 256))
    mask = edges.point(lambda value: value * 14 // 255)
    shadow = Image.new("RGBA", image.size, "#17386e")
    shadow.putalpha(ImageChops.offset(mask, 1, 1))
    highlight = Image.new("RGBA", image.size, "#ffffff")
    highlight.putalpha(mask)
    Image.alpha_composite(shadow, highlight).save(ASSETS / "app-relief.png")


if __name__ == "__main__":
    main()
