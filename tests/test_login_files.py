"""Таблицы с доступами: строки человека, файлы браузеров и менеджеров паролей."""
import pytest

from antidetect.login_files import LoginReader
from antidetect.structures import LoginColumn

KEY = 'JBSWY3DPEHPK3PXP'


def read(text: str) -> list[tuple[str, str, str, str]]:
    """Сайт, логин, пароль и ключ каждой записи."""
    return [
        (row.login.site, row.login.login, row.login.password, row.login.two_factor.secret if row.login.two_factor else '')
        for row in LoginReader().parse(text)
        if row.login
    ]


@pytest.mark.parametrize('line', [
    f'shop.example, ann@mail.example, Kq7-violet, {KEY}',
    f'shop.example:ann@mail.example:Kq7-violet:{KEY}',
    f'https://www.shop.example/login:ann@mail.example:Kq7-violet:{KEY}',
    f'shop.example\tann@mail.example\tKq7-violet\t{KEY}',
    f'shop.example;ann@mail.example;Kq7-violet;{KEY}',
    f'shop.example|ann@mail.example|Kq7-violet|{KEY}',
    f'site,login,password,2fa\nshop.example,ann@mail.example,Kq7-violet,{KEY}',
    f'Password,Username,URL,otpauth\nKq7-violet,ann@mail.example,https://shop.example/,otpauth://totp/x?secret={KEY}',
])
def test_same_login_in_any_format(line: str):
    """Разделитель и порядок колонок с названиями не важны, адрес становится сайтом."""
    assert read(line) == [('shop.example', 'ann@mail.example', 'Kq7-violet', KEY)]


@pytest.mark.parametrize('text', [
    # Google Chrome.
    'name,url,username,password,note\nShop,https://shop.example/login,ann,"Kq7,""x""",Mine\n',
    # Firefox.
    '"url","username","password","httpRealm","formActionOrigin","guid","timeCreated"\n"https://shop.example","ann","Kq7,""x""",,"https://shop.example","{1}","1"\n',
    # Bitwarden.
    'folder,favorite,type,name,notes,fields,reprompt,login_uri,login_username,login_password,login_totp\n,,login,Shop,,,0,https://shop.example,ann,"Kq7,""x""",\n',
])
def test_files_of_password_managers(text: str):
    """Пароль с запятой и кавычками из CSV приходит целым."""
    assert read(text) == [('shop.example', 'ann', 'Kq7,"x"', '')]


def test_password_of_pasted_line_keeps_quotes():
    """Кавычка в строке без заголовка это часть пароля, а не начало длинной клетки."""
    text = 'shop.example, ann, "Kq7!x\nforum.example, bob, pa"ss'
    assert read(text) == [('shop.example', 'ann', '"Kq7!x', ''), ('forum.example', 'bob', 'pa"ss', '')]


def test_wrong_lines_are_named():
    """Слово вместо доступа, кривой ключ или пустая строка: номер и причина, остальные строки берутся."""
    rows = LoginReader().parse('shop.example, ann, Kq7\nann\n\nshop.example, bob, Kq7, 482193\n, ,\n')
    assert [row.number for row in rows if row.problem] == [2, 4, 5]
    problems = [row.problem for row in rows if row.problem]
    assert 'needs a login and a password' in problems[0]
    assert 'This is a code, not a key' in problems[1]
    assert 'no login and no password' in problems[2]
    assert 'Kq7' not in ''.join(problems)


def test_app_of_phone_is_no_site():
    """Chrome хранит и пароли приложений Android: сайтом они не становятся."""
    [row] = LoginReader().parse('url,username,password\nandroid://hash@com.shop.app/,ann,Kq7')
    assert row.problem


@pytest.mark.parametrize('text', ['', '\n \n', 'url,username,password\n'])
def test_nothing_to_take(text: str):
    """Пустой текст и файл из одного заголовка."""
    assert not LoginReader().parse(text)


def test_backup_codes_and_note():
    """Запасные коды и заметка приходят из своих колонок."""
    [row] = LoginReader().parse('site,login,password,backup codes,note\nshop.example,ann,Kq7,1f4a-88b2 77c0-19de,Mine')
    assert (row.login.backup_codes, row.login.note) == (['1f4a-88b2', '77c0-19de'], 'Mine')


@pytest.mark.parametrize('line', ['ann.smith:Kq7-violet', 'ann.smith;Kq7-violet;', f'ann.smith|Kq7-violet|{KEY}'])
def test_login_without_site(line: str):
    """Продавцы пишут «логин:пароль»: логин с точкой сайтом не становится, сайт даёт один ответ на все строки."""
    reader = LoginReader()
    table = reader.read_table(line)
    if KEY in line:
        assert not reader.is_clear(table)
        assert reader.guess_columns(table) == [LoginColumn.LOGIN, LoginColumn.PASSWORD, LoginColumn.TWO_FACTOR]
        return

    [row] = reader.parse(line)
    assert (row.login.site, row.login.login, row.login.password) == ('', 'ann.smith', 'Kq7-violet')
    [row] = reader.parse(line, site='https://www.shop.example/login')
    assert (row.login.site, row.login.address) == ('shop.example', 'https://www.shop.example/login')


@pytest.mark.parametrize(('line', 'columns'), [
    (f'shop.example;ann;Kq7;ann@mail.example;Mv2;{KEY}', ['site', 'login', 'password', None, None, 'two_factor']),
    (f'ann;Kq7;ann@mail.example;Mv2;{KEY.lower()}', ['login', 'password', None, None, 'two_factor']),
    (f'{KEY};shop.example;ann;Kq7;x', ['two_factor', 'login', 'password', None, None]),
])
def test_unusual_columns_are_asked(line: str, columns: list[str | None]):
    """Столбцов больше, чем мы знаем: их назовёт человек, догадка уже стоит, а запись по его ответу полная."""
    reader = LoginReader()
    table = reader.read_table(line)
    assert not reader.is_clear(table)
    assert reader.guess_columns(table) == columns
    named = table._replace(columns={LoginColumn.LOGIN: [1], LoginColumn.PASSWORD: [2]})
    [row] = reader.parse_table(named)
    assert (row.login.login, row.login.password, row.login.two_factor) == (*line.split(';')[1:3], None)


@pytest.mark.parametrize('text', [
    'url,username,password,extra,more,columns\nshop.example,ann,Kq7,a,b,c',
    f'shop.example, ann, Kq7, {KEY}',
    'shop.example, ann, password',
    'ann, Kq7',
])
def test_usual_columns_are_not_asked(text: str):
    """Таблица с названиями и строки в обычном порядке идут без вопросов."""
    reader = LoginReader()
    assert reader.is_clear(reader.read_table(text))
