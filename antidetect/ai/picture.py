import io

from PIL import Image, ImageDraw, ImageFont

from antidetect.ai.constants import PICTURE_SIDE
from antidetect.ai.structures import Box, PageElement


class PagePicture:
    """
    Screenshot of the window for a model: a square of 1000 pixels with a grey margin.
    """

    def __init__(self, screenshot: bytes, width: float, height: float):
        # Some models answer in pixels, others in thousandths of a side: here both are the same.
        self.scale: float = PICTURE_SIDE / max(width, height)
        image: Image.Image = Image.open(io.BytesIO(screenshot)).convert('RGB')
        self.size: tuple[int, int] = (round(width * self.scale), round(height * self.scale))
        self.image: Image.Image = image.resize(self.size)
        self.draw: ImageDraw.ImageDraw = ImageDraw.Draw(self.image)
        self.font: ImageFont.ImageFont = ImageFont.load_default(size=13)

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

    def add_number(self, element: PageElement):
        """
        Write the number of a control at its left top corner.
        """
        left, top, _, _ = self._scale_box(element.box)
        text: str = str(element.number)
        width: float = self.draw.textlength(text, font=self.font)
        self.draw.rectangle((left, top, left + width + 4, top + 15), fill='#d40078')
        self.draw.text((left + 2, top), text, fill='white', font=self.font)

    def generate_page(self) -> bytes:
        """
        Return the picture without the margin, as a JPEG for a person.
        """
        output: io.BytesIO = io.BytesIO()
        self.image.save(output, 'JPEG', quality=80)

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
