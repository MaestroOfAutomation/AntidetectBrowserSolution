import io

from PIL import Image, ImageDraw, ImageFont

from antidetect.ai.constants import MOUSE_ARROW, MOUSE_COLOR, PICTURE_SIDE
from antidetect.ai.structures import Box, MouseTrail, PageElement


class PagePicture:
    """
    Screenshot of the window for a model: a square of 1000 pixels with a grey margin.
    """

    def __init__(self, screenshot: bytes, pixel_ratio: float):
        image: Image.Image = Image.open(io.BytesIO(screenshot)).convert('RGB')
        # Some models answer in pixels, others in thousandths of a side: here both are the same.
        self.scale: float = PICTURE_SIDE * pixel_ratio / max(image.size)
        self.size: tuple[int, int] = tuple(
            round(side * self.scale / pixel_ratio)
            for side in image.size
        )
        self.image: Image.Image = image.resize(self.size)
        self.draw: ImageDraw.ImageDraw = ImageDraw.Draw(self.image)
        self.font: ImageFont.ImageFont = ImageFont.load_default(size=13)
        self.number_height: float = 15.0

    def _scale_box(self, box: Box) -> Box:
        """
        Return the left, top, right and bottom side of a place on the picture.
        """
        x, y, width, height = (side * self.scale for side in box)

        return x, y, x + width, y + height

    def cover(self, box: Box):
        """
        Paint over a place with a secret value.
        """
        left, top, right, bottom = self._scale_box(box)
        if right > left and bottom > top:
            self.draw.rectangle((left, top, right, bottom), fill='#808080')

    def _find_place(self, box: Box, width: float, others: list[Box]) -> tuple[float, float]:
        """
        Return the place next to a control where a number covers the fewest others.
        """
        left, top, right, bottom = self._scale_box(box)
        places: list[tuple[float, float]] = [
            (x, y)
            for x, y in (
                (left - width, top),
                (left, top - self.number_height),
                (right, top),
                (left, bottom),
            )
            if 0 <= x <= self.size[0] - width and 0 <= y <= self.size[1] - self.number_height
        ]
        counts: list[int] = [0] * len(places)
        for other in others:
            other_left, other_top, other_right, other_bottom = self._scale_box(other)
            for index, (x, y) in enumerate(places):
                is_beside: bool = other_left >= x + width or other_right <= x
                is_above: bool = other_top >= y + self.number_height or other_bottom <= y
                counts[index] += not is_beside and not is_above

        return places[counts.index(min(counts))] if places else (left, top)

    def add_number(self, element: PageElement, others: list[Box]):
        """
        Write the number of a control beside it: a tick under the number cannot be seen.
        """
        text: str = str(element.number)
        width: float = self.draw.textlength(text, font=self.font) + 4
        x, y = self._find_place(box=element.box, width=width, others=others)
        self.draw.rectangle((x, y, x + width, y + self.number_height), fill='#d40078')
        self.draw.text((x + 2, y), text, fill='white', font=self.font)

    def _draw_mouse(self, trail: MouseTrail) -> Image.Image:
        """
        Return a copy of the picture with the way of the mouse, its presses and its arrow.
        """
        # Workaround: Pillow draws rough edges, a smaller copy of the layer has smooth ones.
        zoom: int = 2
        layer: Image.Image = Image.new('RGBA', (self.size[0] * zoom, self.size[1] * zoom))
        draw: ImageDraw.ImageDraw = ImageDraw.Draw(layer)
        points, presses = (
            [(x * self.scale * zoom, y * self.scale * zoom) for x, y in places]
            for places in (trail.points, trail.presses)
        )
        for color, edge in (('white', zoom), (MOUSE_COLOR, 0)):
            width: int = 3 * zoom + 2 * edge
            radius: int = 12 * zoom + edge
            if len(points) > 1:
                draw.line(points, fill=color, width=width, joint='curve')
            for x, y in presses:
                circle: Box = (x - radius, y - radius, x + radius, y + radius)
                draw.ellipse(circle, outline=color, width=width)
        if points:
            left, top = points[-1]
            arrow: list[tuple[float, float]] = [
                (left + x * zoom, top + y * zoom)
                for x, y in MOUSE_ARROW
            ]
            draw.polygon(arrow, fill='black', outline='white', width=2 * zoom)
        layer = layer.resize(self.size)
        image: Image.Image = self.image.copy()
        image.paste(layer, mask=layer)

        return image

    def generate_page(self, trail: MouseTrail) -> bytes:
        """
        Return the picture without the margin and with the mouse, as a JPEG for a person.
        """
        output: io.BytesIO = io.BytesIO()
        self._draw_mouse(trail).save(output, 'JPEG', quality=80)

        return output.getvalue()

    def generate_square(self) -> bytes:
        """
        Return the picture with the margin, as a JPEG for a model.
        """
        square: Image.Image = Image.new('RGB', (PICTURE_SIDE, PICTURE_SIDE), '#808080')
        square.paste(self.image, (0, 0))
        output: io.BytesIO = io.BytesIO()
        square.save(output, 'JPEG', quality=80)

        return output.getvalue()
