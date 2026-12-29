import re
from collections import Counter
from typing import NamedTuple

from antidetect.ai.constants import (
    CONTROL_ROLES,
    FIELD_ROLES,
    NAME_LENGTH,
    NEARBY_LENGTH,
    PLACEHOLDER_LENGTH,
    SHOWN_MARKS,
    SWITCH_ROLES,
    TITLE_LENGTH,
)
from antidetect.ai.structures import Box, PageElement
from antidetect.ai.value_book import ValueBook

NODE_PATTERN: re.Pattern = re.compile(
    r'^(?P<role>[a-z]+)'
    r'(?: "(?P<name>(?:[^"\\]|\\.)*)")?'
    r'(?P<marks>(?: \[[^\]]*\])*)'
    r'(?::(?: (?P<text>.*))?)?$',
)
# Icon fonts put their pictures into the private area of Unicode: '\uf005' is a star.
ICON_PATTERN: re.Pattern = re.compile(r'[\ue000-\uf8ff]')
MARK_PATTERN: re.Pattern = re.compile(r'\[([\w-]+)(?:=([^\]]*))?\]')


class SnapshotNode(NamedTuple):
    """
    One line of an aria snapshot with the index of its parent line.
    """
    role: str
    name: str
    text: str
    mark_by_name: dict[str, str]
    parent: int | None
    box: Box


class SnapshotParser:
    """
    Parser of page.aria_snapshot(mode='ai', boxes=True) into controls and texts.
    """

    def __init__(self, snapshot: str, book: ValueBook):
        self.book: ValueBook = book
        self.secret_boxes: list[Box] = []
        self.nodes: list[SnapshotNode] = []
        self.children_by_index: list[list[SnapshotNode]] = []
        self.url_by_index: dict[int, str] = {}
        self.placeholder_by_index: dict[int, str] = {}
        self.max_label_px: tuple[float, float] = (400.0, 80.0)
        self.label_reach: int = 5
        self._parse_nodes(snapshot)
        self.texts: list[list[str]] = self._generate_texts()
        self.control_indexes: list[int] = [
            index
            for index in range(len(self.nodes))
            if self._is_control(index) and not self._is_wrapper(index)
        ]

    @staticmethod
    def _parse_line(line: str) -> tuple[int, str]:
        """
        Parse the depth and the YAML scalar of a line: "  - 'link \"It''s\"':" -> (2, link "It's":).
        """
        body: str = line.lstrip(' ')
        depth: int = len(line) - len(body)
        body = body.removeprefix('- ')
        if body.startswith("'"):
            quoted, _, tail = body[1:].rpartition("'")
            body = quoted.replace("''", "'") + tail

        return depth, body

    @staticmethod
    def _clean_text(text: str) -> str:
        """
        Return a text without quotes, icons and repeated spaces.
        """
        text = text.strip()
        if len(text) > 1 and text.startswith('"') and text.endswith('"'):
            text = text[1:-1]
        text = re.sub(r'\\(.)', r'\1', text)

        return ' '.join(ICON_PATTERN.sub(' ', text).split())

    def _determine_box(self, raw_box: str | None, parent: int | None) -> Box:
        """
        Parse '401,773,195,34', from the corner of the window for a node in a frame too.
        """
        if raw_box is None:
            return self.nodes[parent].box if parent is not None else (0.0, 0.0, 0.0, 0.0)

        x, y, width, height = (float(part) for part in raw_box.split(','))
        while parent is not None:
            # Chrome counts the boxes inside a frame from the corner of the frame.
            if self.nodes[parent].role == 'iframe':
                x += self.nodes[parent].box[0]
                y += self.nodes[parent].box[1]
                break

            parent = self.nodes[parent].parent

        return x, y, width, height

    def _find_label(self, parent: int | None) -> SnapshotNode | None:
        """
        Return the small block that a page shows in place of a check box without a size.
        """
        if parent is None or 'ref' not in self.nodes[parent].mark_by_name:
            return None

        width, height = self.nodes[parent].box[2:]
        max_width, max_height = self.max_label_px
        is_small: bool = width <= max_width and height <= max_height

        return self.nodes[parent] if is_small else None

    def _parse_nodes(self, snapshot: str):
        """
        Parse the lines into nodes, keep the addresses of links and the placeholders of fields.
        """
        open_nodes: list[tuple[int, int]] = []
        for line in snapshot.splitlines():
            depth, body = self._parse_line(line)
            while open_nodes and open_nodes[-1][0] >= depth:
                open_nodes.pop()
            parent: int | None = open_nodes[-1][1] if open_nodes else None
            if body.startswith('/url: ') and parent is not None:
                self.url_by_index[parent] = self.book.hide(body.removeprefix('/url: '))
                continue

            if body.startswith('/placeholder: ') and parent is not None:
                # Playwright has no such line for a field without a label: there it is the name.
                placeholder: str = self._clean_text(body.removeprefix('/placeholder: '))
                self.placeholder_by_index[parent] = self.book.hide(placeholder)
                continue

            node_match: re.Match | None = NODE_PATTERN.match(body)
            if not node_match:
                continue

            mark_by_name: dict[str, str] = dict(MARK_PATTERN.findall(node_match['marks']))
            box: Box = self._determine_box(raw_box=mark_by_name.get('box'), parent=parent)
            # '- checkbox "Night mode" [checked] [box=147,251,0,0]' of a switch in its label.
            if node_match['role'] in SWITCH_ROLES and 'ref' not in mark_by_name:
                label: SnapshotNode | None = self._find_label(parent)
                if label:
                    mark_by_name['ref'] = label.mark_by_name['ref']
                    box = label.box
            name: str = self._clean_text(node_match['name'] or '')
            text: str = self._clean_text(node_match['text'] or '')
            node: SnapshotNode = SnapshotNode(
                role=node_match['role'],
                name=self.book.hide(name),
                text=self.book.hide(text),
                mark_by_name=mark_by_name,
                parent=parent,
                box=box,
            )
            # A line shows only the start of a long text: a cut password is not found any more.
            if (node.name, node.text) != (name, text):
                self.secret_boxes.append(box)
            self.nodes.append(node)
            self.children_by_index.append([])
            if parent is not None:
                self.children_by_index[parent].append(node)
            open_nodes.append((depth, len(self.nodes) - 1))

    def _is_framed(self, index: int) -> bool:
        """
        Check if a node lies in a frame of the page.
        """
        parent: int | None = self.nodes[index].parent
        while parent is not None and self.nodes[parent].role != 'iframe':
            parent = self.nodes[parent].parent

        return parent is not None

    def _is_inside_field(self, index: int) -> bool:
        """
        Check if a node is the value of a field: '- textbox "Card":' -> '  - text: 4111'.
        """
        parent: int | None = self.nodes[index].parent

        return parent is not None and self.nodes[parent].role in FIELD_ROLES

    def _is_closed_option(self, index: int) -> bool:
        """
        Check if a node is an option of a closed <select>: '- option "UK" [box=0,0,0,0]'.
        """
        node: SnapshotNode = self.nodes[index]

        return node.role == 'option' and node.box[2] == 0.0

    def _generate_texts(self) -> list[list[str]]:
        """
        Generate the texts inside every node, without what is typed into fields.
        """
        texts: list[dict[str, None]] = [{} for _ in self.nodes]
        for index, node in enumerate(self.nodes):
            is_field: bool = node.role in FIELD_ROLES
            own_text: str = node.name or ('' if is_field else node.text)
            if not own_text or self._is_inside_field(index) or self._is_closed_option(index):
                continue

            ancestor: int | None = index
            while ancestor is not None:
                texts[ancestor][own_text] = None
                ancestor = self.nodes[ancestor].parent

        return [list(inner_texts) for inner_texts in texts]

    def _is_control(self, index: int) -> bool:
        """
        Check if a person can use a node: a control, or a block with the hand cursor of its own.
        """
        node: SnapshotNode = self.nodes[index]
        if 'ref' not in node.mark_by_name or self._is_closed_option(index):
            return False

        if node.role in CONTROL_ROLES:
            return True

        if 'cursor' not in node.mark_by_name:
            return False

        parent: int | None = node.parent
        while parent is not None:
            if self._is_control(parent):
                return False

            parent = self.nodes[parent].parent

        return True

    def _is_wrapper(self, index: int) -> bool:
        """
        Check if a block with the hand cursor only holds a control with the same words.
        """
        if self.nodes[index].role in CONTROL_ROLES or not self.texts[index]:
            return False

        return any(
            child.role in CONTROL_ROLES and [child.name] == self.texts[index]
            for child in self.children_by_index[index]
        )

    def _find_control_above(
        self,
        index: int,
        control_by_index: dict[int, PageElement],
    ) -> PageElement | None:
        """
        Return the control that a node lies in.
        """
        parent: int | None = self.nodes[index].parent
        while parent is not None and parent not in control_by_index:
            parent = self.nodes[parent].parent

        return control_by_index[parent] if parent is not None else None

    def _determine_name(self, index: int) -> str:
        """
        Return the name of a control, or the text inside it.
        """
        node: SnapshotNode = self.nodes[index]
        if node.name or node.role in FIELD_ROLES:
            return node.name[:NAME_LENGTH]

        return ' '.join(self.texts[index])[:NAME_LENGTH]

    def _count_inside(self, indexes: list[int]) -> Counter[int]:
        """
        Count how many of the nodes lie inside every node.
        """
        counter: Counter[int] = Counter()
        for index in indexes:
            ancestor: int | None = self.nodes[index].parent
            while ancestor is not None:
                counter[ancestor] += 1
                ancestor = self.nodes[ancestor].parent

        return counter

    def _list_words(self, index: int, name: str) -> list[str]:
        """
        Return the texts of a block that tell it from others, without the days of a calendar.
        """
        return [
            text
            for text in self.texts[index]
            if text != name and not (len(text) < 3 and text.isalnum())
        ]

    def _generate_nearby(self, index: int, name: str, counter: Counter[int]) -> str:
        """
        Generate the text around a control and the title of the block that has it alone.
        """
        nearby: str = ''
        title: str = ''
        ancestor: int | None = self.nodes[index].parent
        while ancestor is not None and counter[ancestor] == 1:
            words: list[str] = self._list_words(index=ancestor, name=name)
            block_text: str = ', '.join(words)
            if not nearby or len(block_text) <= NEARBY_LENGTH:
                nearby = block_text
            title = words[0] if words else title
            ancestor = self.nodes[ancestor].parent
        # The title of a site says nothing about its only button without a name.
        if ancestor is None:
            return nearby[:NEARBY_LENGTH]

        if not name and not nearby:
            # Both arrows of a calendar stand around the name of its month: '< March 2027 >'.
            block_text = ', '.join(self._list_words(index=ancestor, name=name))
            return block_text if len(block_text) <= NEARBY_LENGTH else ''

        if not nearby.startswith(title):
            nearby = f'{title[:TITLE_LENGTH]}, {nearby}'

        return nearby[:NEARBY_LENGTH]

    def _determine_value(self, index: int, children: list[SnapshotNode]) -> str:
        """
        Return what a field holds: its text, or the chosen option of a <select>.
        """
        node: SnapshotNode = self.nodes[index]
        if node.role not in FIELD_ROLES:
            return ''

        for child in children:
            if child.role == 'option' and 'selected' in child.mark_by_name:
                return child.name

        return node.text or ' '.join(child.text for child in children if child.role == 'text')

    @staticmethod
    def _list_marks(node: SnapshotNode) -> tuple[str, ...]:
        """
        Return the state of a control in words.
        """
        marks: list[str] = [mark for mark in SHOWN_MARKS if mark in node.mark_by_name]
        if node.role in SWITCH_ROLES and 'checked' not in marks:
            marks.append('not checked')

        return tuple(marks)

    def _list_controls(self) -> dict[int, PageElement]:
        """
        Return the controls by the index of their node.
        """
        indexes_by_key: dict[tuple[str, str], list[int]] = {}
        for index in self.control_indexes:
            key: tuple[str, str] = (self.nodes[index].role, self._determine_name(index))
            indexes_by_key.setdefault(key, []).append(index)
        nearby_by_index: dict[int, str] = {}
        for (_, name), indexes in indexes_by_key.items():
            if name and len(indexes) == 1:
                continue

            counter: Counter[int] = self._count_inside(indexes)
            for index in indexes:
                nearby_by_index[index] = self._generate_nearby(
                    index=index,
                    name=name,
                    counter=counter,
                )
        control_by_index: dict[int, PageElement] = {}
        for index in self.control_indexes:
            node: SnapshotNode = self.nodes[index]
            children: list[SnapshotNode] = self.children_by_index[index]
            name: str = self._determine_name(index)
            role: str = node.role
            if role not in CONTROL_ROLES:
                role = 'clickable' if name else 'icon'
            control_by_index[index] = PageElement(
                number=None,
                ref=node.mark_by_name['ref'],
                role=role,
                name=name or self.url_by_index.get(index, '')[:NAME_LENGTH],
                value=self._determine_value(index=index, children=children),
                nearby=nearby_by_index.get(index, ''),
                marks=self._list_marks(node),
                options=tuple(
                    child.name
                    for child in children
                    if child.role == 'option' and child.box[2] == 0.0
                ),
                box=node.box,
                placeholder=self.placeholder_by_index.get(index, '')[:PLACEHOLDER_LENGTH],
                url=self.url_by_index.get(index, ''),
            )

        return control_by_index

    def _is_shown_by_control(
        self,
        index: int,
        control_by_index: dict[int, PageElement],
    ) -> bool:
        """
        Check if a control says the text of a node already.
        """
        text: str = self.nodes[index].name or self.nodes[index].text
        # Trap: the button '2' of a calendar does not show the '2' between '−' and '+' below it.
        near_indexes: range = range(
            index - self.label_reach,
            index + self.label_reach + 1,
        )
        is_label: bool = any(
            control_by_index[near].name == text
            for near in near_indexes
            if near in control_by_index
        )
        if is_label or self._is_inside_field(index):
            return True

        if self._is_closed_option(index):
            return True

        control: PageElement | None = self._find_control_above(
            index=index,
            control_by_index=control_by_index,
        )

        return control is not None and text in control.name

    def parse(self) -> list[PageElement]:
        """
        Return the controls and the texts of the page in the order of the page.
        """
        control_by_index: dict[int, PageElement] = self._list_controls()
        elements: list[PageElement] = []
        for index, node in enumerate(self.nodes):
            element: PageElement | None = control_by_index.get(index)
            text: str = node.name or node.text
            has_words: bool = not element and any(
                letter.isalnum()
                for letter in text
            )
            is_shown: bool = has_words and self._is_shown_by_control(
                index=index,
                control_by_index=control_by_index,
            )
            if has_words and not is_shown:
                element = PageElement(
                    number=None,
                    ref=node.mark_by_name.get('ref', ''),
                    role=node.role if node.name else 'text',
                    name=text,
                    value='',
                    nearby='',
                    marks=(
                        self._list_marks(node)
                        if node.role in SWITCH_ROLES
                        else ()
                    ),
                    options=(),
                    box=node.box,
                )
            if not element:
                continue

            # A block with one child has no cursor in the snapshot: a suggestion looks like a text.
            if element.ref:
                element = element._replace(number=len(elements) + 1)
            elements.append(element._replace(is_framed=self._is_framed(index)))

        return elements
