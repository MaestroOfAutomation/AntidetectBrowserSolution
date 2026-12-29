import csv
import re
from io import StringIO

from antidetect.constants import LOGIN_COLUMN_NAMES, LOGIN_SEPARATORS
from antidetect.login_vault import LoginVaultError
from antidetect.logins import LoginBook
from antidetect.structures import (
    LoginColumn,
    ParsedLogin,
    SiteLogin,
    TwoFactorKey,
)
from antidetect.two_factor import TwoFactorError, TwoFactorMaker


class LoginReader:
    """
    Reader of pasted lines and of the tables of browsers, password managers and AdsPower.
    """

    def __init__(self):
        self.maker: TwoFactorMaker = TwoFactorMaker()

    @staticmethod
    def _find_columns(cells: list[str]) -> dict[LoginColumn, list[int]]:
        """
        Return the places of the known columns in a first row, nothing for a row with an account.
        """
        names: list[str] = [
            cell.casefold().strip(' "').replace('_', ' ')
            for cell in cells
        ]
        columns: dict[LoginColumn, list[int]] = {
            column: [names.index(name) for name in known_names if name in names]
            for column, known_names in LOGIN_COLUMN_NAMES.items()
        }
        has_names: bool = bool(
            columns[LoginColumn.PASSWORD]
            or columns[LoginColumn.LOGIN],
        )

        return columns if has_names else {}

    @staticmethod
    def _is_site(text: str) -> bool:
        """
        Check if a cell is a site: 'shop.example', not 'ann@shop.example' and not a password.
        """
        host: str = text.partition('://')[2] or text

        return bool(
            re.fullmatch(r'(?:[\w-]+\.)+[^\W\d_]{2,}(?::\d+)?(?:[/?#]\S*)?', host),
        )

    def _cut_line(self, line: str, separator: str) -> list[str]:
        """
        Cut a line without a header: 'https://shop.example/login:ann:Kq7' has a ':' of its own.
        """
        cells: list[str] = (
            re.split(r':(?!//)', line)
            if separator == ':'
            else line.split(separator)
        )

        return [cell.strip() for cell in cells]

    def _find_separator(self, line: str) -> str:
        """
        Return what divides the cells, a password can have any of these signs too.
        """
        separators: list[str] = [
            separator
            for separator in LOGIN_SEPARATORS
            if separator in line
        ]
        for separator in separators:
            cells: list[str] = self._cut_line(line=line, separator=separator)
            if self._find_columns(cells) or self._is_site(cells[0]):
                return separator

        return separators[0] if separators else '\t'

    def _split_rows(self, text: str) -> list[tuple[int, list[str]]]:
        """
        Cut a text into rows of cells with the numbers of their lines.
        """
        first_line: str = next(filter(str.strip, text.splitlines()), '')
        separator: str = self._find_separator(first_line)
        # Only a file with a header has quotes: '"Qw7!x' of a pasted line would swallow the next.
        if not self._find_columns(self._cut_line(line=first_line, separator=separator)):
            return [
                (number, self._cut_line(line=line, separator=separator))
                for number, line in enumerate(text.splitlines(), 1)
                if line.strip()
            ]

        rows: list[tuple[int, list[str]]] = []
        reader = csv.reader(StringIO(text, newline=''), delimiter=separator)
        for cells in reader:
            if any(map(str.strip, cells)):
                rows.append((reader.line_num, [cell.strip() for cell in cells]))

        return rows

    @staticmethod
    def _take_cells(
        cells: list[str],
        columns: dict[LoginColumn, list[int]],
    ) -> dict[LoginColumn, str]:
        """
        Return the cells of a row by their columns, the first full one of several.
        """
        return {
            column: next(
                (cells[index] for index in indexes if index < len(cells) and cells[index]),
                '',
            )
            for column, indexes in columns.items()
        }

    def _guess_cells(self, cells: list[str]) -> dict[LoginColumn, str]:
        """
        Return the cells of a row without a header: site, login, password, 2FA key.
        """
        order: tuple[LoginColumn, ...] = (
            LoginColumn.SITE,
            LoginColumn.LOGIN,
            LoginColumn.PASSWORD,
            LoginColumn.TWO_FACTOR,
        )
        if not self._is_site(cells[0]):
            order = order[1:]

        return dict(zip(order, cells, strict=False))

    def _make_login(self, cell_by_column: dict[LoginColumn, str]) -> SiteLogin:
        """
        Make an account of the cells of a row.
        """
        address: str = cell_by_column.get(LoginColumn.SITE, '')
        if not address:
            raise LoginVaultError('the line does not start with a site, such as shop.example')

        site: str = LoginBook.parse_site(address)
        key_text: str = cell_by_column.get(LoginColumn.TWO_FACTOR, '')
        two_factor: TwoFactorKey | None = None
        if key_text:
            two_factor = self.maker.parse_key(key_text)
        login: SiteLogin = SiteLogin(
            site=site,
            address=LoginBook.parse_address(address),
            login=cell_by_column.get(LoginColumn.LOGIN, ''),
            password=cell_by_column.get(LoginColumn.PASSWORD, ''),
            two_factor=two_factor,
            backup_codes=re.findall(
                r'[^\s,;]+',
                cell_by_column.get(LoginColumn.BACKUP_CODES, ''),
            ),
            note=cell_by_column.get(LoginColumn.NOTE, ''),
        )
        if not login.login and not login.password:
            raise LoginVaultError('there is no login and no password')

        return login

    def parse(self, text: str) -> list[ParsedLogin]:
        """
        Parse a table with or without a header: 'shop.example,ann,Kq7-violet,JBSWY3DPEHPK3PXP'.
        """
        rows: list[tuple[int, list[str]]] = self._split_rows(text)
        if not rows:
            return []

        columns: dict[LoginColumn, list[int]] = self._find_columns(rows[0][1])
        parsed: list[ParsedLogin] = []
        for number, cells in rows[1:] if columns else rows:
            cell_by_column: dict[LoginColumn, str] = (
                self._take_cells(cells=cells, columns=columns)
                if columns
                else self._guess_cells(cells)
            )
            try:
                login: SiteLogin = self._make_login(cell_by_column)

            except (LoginVaultError, TwoFactorError) as error:
                parsed.append(ParsedLogin(number=number, problem=str(error)))
                continue

            parsed.append(ParsedLogin(number=number, login=login))

        return parsed
