import re
from collections import Counter

from antidetect.ai.constants import (
    CELL_ROLES,
    CHANGED_LINES_TEXT,
    FORM_ROLES,
    GRID_CELL_ROLE,
    MORE_LINES_TEXT,
    PLACE_TITLES,
    SAME_LINES_TEXT,
)
from antidetect.ai.structures import Box, PageElement, PageView

LINE_PATTERN: re.Pattern[str] = re.compile(r'\[(?P<number>\d+)\] (?P<title>(?P<role>[a-z]+).*)')


class PageDigest:
    """
    Page in fewer lines for a program that pays for every one of them.
    """

    def __init__(self, view: PageView):
        self.view: PageView = view
        self.address: str = f'Address: {view.url}'
        self.kept_roles: frozenset[str] = FORM_ROLES | {'button', 'heading', 'tab'}
        self.max_place_lines: int = 20
        self.column_gap_px: float = 12.0
        self.lines: list[str] = self._shorten_places(
            self._join_cells(view.text.splitlines()),
        )

    @property
    def text(self) -> str:
        """
        Return the short page.
        """
        return '\n'.join(self.lines)

    @staticmethod
    def is_same_row(box: Box, next_box: Box) -> bool:
        """
        Check if a box stands to the right of another one in the same line of the page.
        """
        x, y, width, height = box
        next_x, next_y, _, next_height = next_box
        middle_gap: float = abs(y + height / 2 - next_y - next_height / 2)
        is_right: bool = next_x >= x + width / 2

        return is_right and middle_gap < min(height, next_height) / 2

    def _join_cells(self, lines: list[str]) -> list[str]:
        """
        Join the cells of each row of a table: 'row: Chair 1 | $23 | 7'.
        """
        element_by_number: dict[int, PageElement] = self.view.element_by_number
        joined: list[str] = []
        last_box: Box | None = None
        for line in lines:
            match_line: re.Match[str] | None = LINE_PATTERN.match(line)
            element: PageElement | None = None
            if match_line and match_line['role'] in CELL_ROLES:
                element = element_by_number.get(int(match_line['number']))
            if not element:
                last_box = None
                joined.append(line)
                continue

            words: str = element.name
            if element.role == GRID_CELL_ROLE:
                # A calendar: two months have a '12', only the number tells them apart.
                words = f'[{element.number}] {words}'
            is_next: bool = last_box is not None and self.is_same_row(
                box=last_box,
                next_box=element.box,
            )
            if is_next:
                joined[-1] += f' | {words}'
            else:
                joined.append(f'row: {words}')
            last_box = element.box

        return joined

    def _shorten_place(self, lines: list[str]) -> list[str]:
        """
        Return the headings, fields and buttons of a long place outside the screen, each once.
        """
        if len(lines) <= self.max_place_lines:
            return lines

        line_by_title: dict[str, str] = {}
        for line in lines:
            match_line: re.Match[str] | None = LINE_PATTERN.match(line)
            if match_line and match_line['role'] in self.kept_roles:
                # '[92] button "Add to cart" near: Sofa 28, $128.00'
                title: str = match_line['title'].partition(' near: ')[0]
                line_by_title.setdefault(title, line)
        kept_lines: list[str] = list(line_by_title.values())

        return [*kept_lines[:self.max_place_lines], MORE_LINES_TEXT]

    def _shorten_places(self, lines: list[str]) -> list[str]:
        """
        Shorten what is above and below the screen.
        """
        shortened: list[str] = []
        place_lines: list[str] | None = None
        for line in lines:
            if not line.startswith(PLACE_TITLES):
                (shortened if place_lines is None else place_lines).append(line)
                continue

            shortened += self._shorten_place(place_lines or [])
            place_lines = None if line.startswith('ON ') else []
            # 'BELOW THE SCREEN, first lines of 279:' -> 'BELOW THE SCREEN, 279 lines:'
            shortened.append(re.sub(r'(?:first|last) lines of (\d+)', r'\1 lines', line))

        return shortened + self._shorten_place(place_lines or [])

    @staticmethod
    def _subtract(lines: list[str], known_lines: list[str]) -> list[str]:
        """
        Return the lines that are not among the known ones, each of these counts once.
        """
        count_by_line: Counter[str] = Counter(known_lines)
        left_lines: list[str] = []
        for line in lines:
            if count_by_line[line]:
                count_by_line[line] -= 1
            elif not line.startswith((*PLACE_TITLES, MORE_LINES_TEXT)):
                left_lines.append(line)

        return left_lines

    def _is_there(self, line: str) -> bool:
        """
        Check if the page still has what a line shows, maybe with another state or further below.
        """
        numbered: re.Match[str] | None = LINE_PATTERN.match(line)
        if numbered:
            return int(numbered['number']) in self.view.element_by_number

        names: set[str] = {element.name for element in self.view.elements}
        if line.startswith('row: '):
            cells: list[str] = line.removeprefix('row: ').split(' | ')
            return all(re.sub(r'^\[\d+\] ', '', cell) in names for cell in cells)

        return any(f'text "{name}"' == line for name in names)

    def find_changes(self, old_text: str) -> str | None:
        """
        Return the lines that are new since an older answer, None when the whole page is shorter.
        """
        old_lines: list[str] = old_text.splitlines()
        if self.address not in self.lines or self.address not in old_lines:
            return None

        new_lines: list[str] = self._subtract(
            lines=self.lines,
            known_lines=old_lines,
        )
        gone_lines: list[str] = [
            line
            for line in self._subtract(lines=old_lines, known_lines=self.lines)
            if not self._is_there(line)
        ]
        if 2 * (len(new_lines) + len(gone_lines)) >= len(self.lines):
            return None

        return '\n'.join((
            self.address,
            CHANGED_LINES_TEXT if new_lines or gone_lines else SAME_LINES_TEXT,
            *new_lines,
            *(f'gone: {line}' for line in gone_lines),
        ))

    def _is_beside(
        self,
        element: PageElement,
        next_element: PageElement,
    ) -> bool:
        """
        Check if an element goes on in the line of the one before it.
        """
        box: Box = element.box
        next_box: Box = next_element.box
        # '<li><a>Sofa 97</a> $197.00</li>': the price has no box of its own, only that of its <li>.
        # 'Line 1<br>Line 2': two texts with the box of one <div> are two lines.
        is_rest: bool = (
            next_element.number is None
            and box != next_box
            and element.is_inside(next_box)
        )
        if is_rest:
            next_box = (box[0] + box[2], *next_box[1:])

        return self.is_same_row(box=box, next_box=next_box)

    def join_words(
        self,
        line_by_element: list[tuple[PageElement, str]],
    ) -> list[str]:
        """
        Join the words that stand in one line of the page: 'Sofa 97 | $197.00 | Add to cart'.
        """
        joined: list[str] = []
        last_element: PageElement | None = None
        for element, line in line_by_element:
            if not line:
                continue

            is_beside: bool = last_element is not None and self._is_beside(
                element=last_element,
                next_element=element,
            )
            if is_beside:
                right: float = last_element.box[0] + last_element.box[2]
                is_column: bool = (
                    element.role in CELL_ROLES
                    or element.box[0] - right > self.column_gap_px
                )
                joined[-1] += f'{" | " if is_column else " "}{line}'
            else:
                joined.append(line)
            last_element = element

        return joined
