import csv
import re
from io import StringIO

from antidetect.constants import LOGIN_COLUMN_NAMES, LOGIN_SEPARATORS
from antidetect.login_vault import LoginVaultError
from antidetect.logins import LoginBook
from antidetect.structures import (
    LoginColumn,
    LoginTable,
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
        if not self._find_columns(
            self._cut_line(line=first_line, separator=separator),
        ):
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
                (
                    cells[index]
                    for index in indexes
                    if index < len(cells) and cells[index]
                ),
                '',
            )
            for column, indexes in columns.items()
        }

    def _guess_order(self, cells: list[str]) -> list[LoginColumn]:
        """
        Return what the cells of a row without a header are: site, login, password, 2FA key.
        """
        order: list[LoginColumn] = [
            LoginColumn.LOGIN,
            LoginColumn.PASSWORD,
            LoginColumn.TWO_FACTOR,
        ]
        # 'ann.smith:Kq7' looks like a site with a login, but nobody sends those without passwords.
        filled_count: int = sum(map(bool, cells))
        has_site: bool = self._is_site(cells[0]) and filled_count > 2

        return [LoginColumn.SITE, *order] if has_site else order

    def _is_key(self, text: str) -> bool:
        """
        Check if a cell is a 2FA key and not a short password or a word: 'password' is base32 too.
        """
        try:
            return len(self.maker.parse_key(text).secret) >= 16

        except TwoFactorError:
            return False

    def _make_login(self, cell_by_column: dict[LoginColumn, str]) -> SiteLogin:
        """
        Make an account of the cells of a row.
        """
        address: str = cell_by_column.get(LoginColumn.SITE, '')
        # Sellers of accounts leave it out: 'ann@mail.example:Kq7-violet'.
        site: str = LoginBook.parse_site(address) if address else ''
        key_text: str = cell_by_column.get(LoginColumn.TWO_FACTOR, '')
        two_factor: TwoFactorKey | None = None
        if key_text:
            two_factor = self.maker.parse_key(key_text)
        login: SiteLogin = SiteLogin(
            site=site,
            address=LoginBook.parse_address(address) if address else '',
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

        if not address and not (login.login and login.password):
            raise LoginVaultError('the line needs a login and a password')

        return login

    def read_table(self, text: str) -> LoginTable:
        """
        Cut a text into a table and find the columns that its first row names.
        """
        rows: list[tuple[int, list[str]]] = self._split_rows(text)
        columns: dict[LoginColumn, list[int]] = (
            self._find_columns(rows[0][1])
            if rows
            else {}
        )

        return LoginTable(
            rows=rows[1:] if columns else rows,
            columns=columns,
            has_header=bool(columns),
        )

    def is_clear(self, table: LoginTable) -> bool:
        """
        Check if the cells of a table without a header are the usual ones in the usual order.
        """
        if table.has_header:
            return True

        cells: list[str] = table.rows[0][1]
        cell_by_column: dict[LoginColumn, str] = dict(
            zip(self._guess_order(cells), cells, strict=False),
        )
        has_more: bool = any(cells[len(cell_by_column):])
        # 'ann.smith:Kq7:JBSWY3DPEHPK3PXP' has its key where a site would have its password.
        has_key_only: bool = (
            LoginColumn.SITE in cell_by_column
            and not cell_by_column.get(LoginColumn.TWO_FACTOR)
            and self._is_key(cell_by_column.get(LoginColumn.PASSWORD, ''))
        )

        return not has_more and not has_key_only

    def guess_columns(self, table: LoginTable) -> list[LoginColumn | None]:
        """
        Return what each column of a table can be, None for one that nobody needs.
        """
        cells: list[str] = table.rows[0][1]
        if self.is_clear(table):
            order: list[LoginColumn] = self._guess_order(cells)

            return [*order, *[None] * len(cells)][:len(cells)]

        key_index: int | None = next(
            (index for index, cell in enumerate(cells) if self._is_key(cell)),
            None,
        )
        free: list[LoginColumn] = [LoginColumn.LOGIN, LoginColumn.PASSWORD]
        if len(cells) > 3 and self._is_site(cells[0]):
            free.insert(0, LoginColumn.SITE)
        columns: list[LoginColumn | None] = []
        for index, cell in enumerate(cells):
            column: LoginColumn | None = None
            if index == key_index:
                column = LoginColumn.TWO_FACTOR
            elif cell and free:
                column = free.pop(0)
            columns.append(column)

        return columns

    def parse_table(self, table: LoginTable) -> list[ParsedLogin]:
        """
        Parse the rows of a table, an account without a site has an empty one.
        """
        parsed: list[ParsedLogin] = []
        for number, cells in table.rows:
            cell_by_column: dict[LoginColumn, str] = (
                self._take_cells(cells=cells, columns=table.columns)
                if table.columns
                else dict(zip(self._guess_order(cells), cells, strict=False))
            )
            try:
                login: SiteLogin = self._make_login(cell_by_column)

            except (LoginVaultError, TwoFactorError) as error:
                parsed.append(ParsedLogin(number=number, problem=str(error)))
                continue

            parsed.append(ParsedLogin(number=number, login=login))

        return parsed

    def parse(self, text: str, site: str = '') -> list[ParsedLogin]:
        """
        Parse a table with or without a header: 'shop.example,ann,Kq7-violet,JBSWY3DPEHPK3PXP'.
        """
        parsed: list[ParsedLogin] = self.parse_table(self.read_table(text))

        return self.add_site(parsed=parsed, address=site) if site else parsed

    @staticmethod
    def add_site(parsed: list[ParsedLogin], address: str) -> list[ParsedLogin]:
        """
        Give a site to the accounts of a table that have none.
        """
        changes: dict[str, str] = {
            'site': LoginBook.parse_site(address),
            'address': LoginBook.parse_address(address),
        }

        return [
            row._replace(login=row.login.model_copy(update=changes))
            if row.login and not row.login.site
            else row
            for row in parsed
        ]
