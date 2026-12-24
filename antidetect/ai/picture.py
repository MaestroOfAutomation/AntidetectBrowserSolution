import io

from PIL import Image, ImageDraw, ImageFont

from antidetect.ai.constants import MOUSE_ARROW, MOUSE_COLOR, PICTURE_SIDE
from antidetect.ai.structures import Box, MouseTrail, PageElement


class PagePicture:
    """
    Screenshot of the window for a model: a square of 1000 pixels with a grey margin.
    """

    def __init__(self, screenshot: bytes, pixel_ratio: float):
        self.pixel_ratio: float = pixel_ratio
        self.screen: Image.Image = Image.open(io.BytesIO(screenshot)).convert('RGB')
        # Some models answer in pixels, others in thousandths of a side: here both are the same.
        self.scale: float = PICTURE_SIDE * pixel_ratio / max(self.screen.size)
        self.size: tuple[int, int] = tuple(
            round(side * self.scale / pixel_ratio)
            for side in self.screen.size
        )
        self.image: Image.Image = self.screen.resize(self.size)
        self.draw: ImageDraw.ImageDraw = ImageDraw.Draw(self.image)
        self.font: ImageFont.ImageFont = ImageFont.load_default(size=13)
        self.number_height: float = 15.0
        self.min_close_up: float = 0.25
        self.min_photo_share: float = 0.25

    @staticmethod
    def _scale_box(box: Box, scale: float) -> Box:
        """
        Return the left, top, right and bottom side of a place at this scale.
        """
        x, y, width, height = (side * scale for side in box)

        return x, y, x + width, y + height

    def cover(self, box: Box):
        """
        Paint over a place with a secret value, for a closer look too.
        """
        drawings: list[tuple[ImageDraw.ImageDraw, float]] = [
            (self.draw, self.scale),
            (ImageDraw.Draw(self.screen), self.pixel_ratio),
        ]
        for draw, scale in drawings:
            left, top, right, bottom = self._scale_box(box=box, scale=scale)
            if right > left and bottom > top:
                draw.rectangle((left, top, right, bottom), fill='#808080')

    def _find_place(self, box: Box, width: float, others: list[Box]) -> tuple[float, float]:
        """
        Return the place next to a control where a number covers the fewest others.
        """
        left, top, right, bottom = self._scale_box(box=box, scale=self.scale)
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
            other_left, other_top, other_right, other_bottom = self._scale_box(
                box=other,
                scale=self.scale,
            )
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

    def find_photo(self, elements: list[PageElement]) -> PageElement | None:
        """
        Return the biggest photo in the window, None when all of them are small.
        """
        width, height = self.screen.size
        area_by_photo: dict[PageElement, float] = {}
        for element in elements:
            # An ad of another site: <iframe title="Advertisement">.
            if element.role != 'img' or element.number is None or element.is_framed:
                continue

            left, top, right, bottom = self._scale_box(
                box=element.box,
                scale=self.pixel_ratio,
            )
            shown_width: float = min(right, width) - max(left, 0.0)
            shown_height: float = min(bottom, height) - max(top, 0.0)
            is_wide: bool = shown_width >= self.min_photo_share * width
            if is_wide and shown_height >= self.min_photo_share * height:
                area_by_photo[element] = shown_width * shown_height

        return max(area_by_photo, key=area_by_photo.get, default=None)

    def _find_span(
        self,
        start: float,
        end: float,
        limit: int,
    ) -> tuple[int, int]:
        """
        Return where a closer look begins and ends on one side, wider than a small thing.
        """
        start, end = max(start, 0.0), min(end, limit)
        least_length: float = self.min_close_up * max(self.screen.size)
        length: float = min(max(end - start, least_length), limit)
        middle: float = (start + end) / 2
        first: float = min(max(middle - length / 2, 0.0), limit - length)

        return round(first), round(first + length)

    def generate_close_up(self, box: Box) -> bytes | None:
        """
        Return a place of the window in the size of a whole picture, None when it is off the screen.
        """
        width, height = self.screen.size
        left, top, right, bottom = self._scale_box(
            box=box,
            scale=self.pixel_ratio,
        )
        if right < 0 or bottom < 0 or left > width or top > height:
            return None

        left, right = self._find_span(start=left, end=right, limit=width)
        top, bottom = self._find_span(start=top, end=bottom, limit=height)
        close_up: Image.Image = self.screen.crop((left, top, right, bottom))
        zoom: float = PICTURE_SIDE / max(close_up.size)
        close_up = close_up.resize(
            tuple(round(side * zoom) for side in close_up.size),
        )
        output: io.BytesIO = io.BytesIO()
        close_up.save(output, 'JPEG', quality=80)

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
