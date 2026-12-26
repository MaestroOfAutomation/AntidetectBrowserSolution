import json
import re
import subprocess

import pytest
from patchright._impl._driver import compute_driver_executable

from antidetect.warm_up import constants
from antidetect.warm_up.links import LinkFilter
from antidetect.warm_up.page_structures import PageLink

PAGE_URL = 'https://www.shop.example/magazine/soups'
TITLE = 'Ten easy dinners for a rainy day'


def make_link(
    url: str = 'https://www.shop.example/magazine/ten-easy-dinners',
    text: str = TITLE,
    marks: str = '',
    is_download: bool = False,
    is_in_menu: bool = False,
    is_ad: bool = False,
) -> PageLink:
    """Ссылка на статью, в которой поменяли одно."""
    return PageLink(
        url=url,
        text=text,
        marks=marks,
        is_download=is_download,
        is_in_menu=is_in_menu,
        is_ad=is_ad,
    )


@pytest.mark.parametrize('link', [
    make_link(),
    make_link(url='http://m.shop.example/a?page=2'),
    # Слова из названия статьи ничего не покупают и никуда не входят.
    make_link(url='https://www.shop.example/how-to-buy-a-used-car', text='How to buy a used car'),
    make_link(url='https://www.shop.example/a', text='What to order at a sushi bar tonight'),
    # В японском названии нет пробелов.
    make_link(url='https://www.shop.example/a', text='簡単な夕食のレシピ集'),
])
def test_article_is_followed(link: PageLink):
    """По статье того же сайта прогрев идёт."""
    assert LinkFilter(PAGE_URL).is_article(link)


@pytest.mark.parametrize('link', [
    make_link(url='https://www.shop.example/login'),
    make_link(url='https://www.shop.example/user/logout?next=/'),
    make_link(url='https://www.shop.example/cart/add?id=7'),
    make_link(url='https://www.shop.example/item?action=delete'),
    make_link(url='https://www.shop.example/a', text='Sign in'),
    make_link(url='https://www.shop.example/a', marks='btn add-to-cart'),
    make_link(url='https://www.shop.example/konto/abmelden'),
    make_link(url='https://www.shop.example/корзина/'),
    make_link(url='https://www.shop.example/%D0%BA%D0%BE%D1%80%D0%B7%D0%B8%D0%BD%D0%B0'),
    make_link(url='https://www.shop.example/files/menu.pdf'),
    make_link(is_download=True),
    make_link(is_ad=True),
    make_link(url='https://abo.shop.example/start'),
    make_link(url='https://other.example/magazine/ten-easy-dinners'),
    make_link(url='https://notshop.example/magazine/ten-easy-dinners'),
    make_link(url='mailto:me@shop.example'),
    make_link(url='tel:+491234567'),
    make_link(url='javascript:void(0)'),
    make_link(url='https://[shop.example/'),
    # Якорь на той же странице никуда не ведёт.
    make_link(url=f'{PAGE_URL}#comments'),
])
def test_unsafe_link_is_left_alone(link: PageLink):
    """Вход, выход, корзина, удаление, файл, реклама, почта, телефон и чужой сайт не нажимаются."""
    assert not LinkFilter(PAGE_URL).is_safe(link)


@pytest.mark.parametrize('link', [
    make_link(text='More'),
    make_link(text='簡単な夕食'),
    make_link(is_in_menu=True),
])
def test_menu_is_no_article(link: PageLink):
    """Короткая ссылка и ссылка из меню не статья."""
    assert not LinkFilter(PAGE_URL).is_article(link)


def test_own_site_with_shop_in_its_name():
    """Свой сайт человека 'shop.brand.example' читается, хотя имя у него магазина."""
    link_filter = LinkFilter('https://shop.brand.example/')
    assert link_filter.is_article(make_link(url='https://shop.brand.example/winter-boots-guide'))


@pytest.mark.parametrize(('url', 'expected'), [
    ('https://shop.example/other', True),
    ('https://www.shop.example/magazine/soups#top', False),
    ('https://ads.example/', False),
    ('about:blank', False),
    ('chrome-error://chromewebdata/', False),
])
def test_page_that_opened(url: str, expected: bool):
    """Дошла ли вкладка до другой страницы сайта, видно по адресу."""
    assert LinkFilter(PAGE_URL).is_other_page(url) is expected


# Скрипт страницы строит RegExp с флагами 'iu': в них часть записей Python не проходит.
WORDS_SCRIPT = """
const [patterns, texts] = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const [accept, refusal, all, topic, other, plain, close, marks] = patterns
  .map(pattern => new RegExp(pattern, 'iu'));
const rank = text => {
  if (refusal.test(text)) return 0;
  if (accept.test(text)) return all.test(text) ? 3 : 2;
  return plain.test(text) ? 1 : 0;
};
console.log(JSON.stringify(texts.map(text => ({
  rank: rank(text), topic: topic.test(text), other: other.test(text), close: close.test(text),
  marks: marks.test(text),
}))));
"""


def read_words(*texts: str) -> list[dict]:
    """Что скрипты страницы думают о каждом тексте, спрашивает node драйвера."""
    node, _ = compute_driver_executable()
    *consent, plain = constants.CONSENT_PATTERNS_JS
    close_words, close_marks = constants.CLOSE_PATTERNS_JS
    patterns = [
        *consent,
        f'^{plain}[.!»>→✓✔]*$',
        f'^(?:{close_words})[.!]*$',
        close_marks,
    ]
    answer = subprocess.run(
        [node, '--eval', WORDS_SCRIPT],
        input=json.dumps([patterns, texts]).encode(),
        capture_output=True,
        check=True,
        timeout=30,
    )

    return json.loads(answer.stdout)


ACCEPT_ALL = (
    'Accept all',
    'Allow all cookies',
    'Alle akzeptieren',
    'Allen Zwecken zustimmen',
    'Tout accepter',
    'Aceptar todo',
    'Aceitar todos os cookies',
    'Accetta tutto',
    'Alles accepteren',
    'Akceptuję wszystkie',
    'Принять все',
    'Прийняти всі',
    'Tümünü kabul et',
    'Přijmout vše',
    'Prijať všetko',
    'Acceptă toate',
    'Összes elfogadása',
    'Godkänn alla',
    'Godkend alle',
    'Godta alle',
    'Hyväksy kaikki',
    'Αποδοχή όλων',
    'すべて同意する',
    '모두 동의',
    '全部接受',
    'Chấp nhận tất cả',
    'Terima semua',
    'ยอมรับทั้งหมด',
    'قبول الكل',
    'אישור הכל',
    'सभी स्वीकार करें',
    'Приеми всички',
    'Prihvati sve',
)
REFUSALS = (
    'Accept only necessary cookies',
    'Do not accept',
    'Reject all',
    'Cookie settings',
    'Nur notwendige akzeptieren',
    'Alle ablehnen',
    'Continuer sans accepter',
    'Tout refuser',
    'Aceptar solo las necesarias',
    'Rechazar todo',
    'Rejeitar todos',
    'Accetta solo necessari',
    'Alleen noodzakelijke accepteren',
    'Akceptuj tylko niezbędne',
    'Принять только необходимые',
    'Не принимаю',
    'Yalnızca zorunlu olanları kabul et',
    '必要なもののみ同意する',
    '필수만 동의',
    '仅接受必要',
)


@pytest.mark.parametrize(('texts', 'expected'), [
    (ACCEPT_ALL, 3),
    (('Accept', 'I agree', 'Zustimmen und weiter', 'J’accepte', 'Принять', '同意する'), 2),
    (('OK', 'Got it!', 'Verstanden', 'Compris', 'Понятно', 'Zamknij', '확인'), 1),
    (('Ciente', 'OK, entendi', 'D’accord', 'Vale', 'Okay, verstanden', 'In Ordnung', 'Zgoda'), 1),
    (REFUSALS, 0),
    (('Subscribe', 'Sign in', 'Buy now', 'Privacy Policy', 'Подписаться'), 0),
])
def test_button_that_accepts_cookies(texts: tuple[str, ...], expected: int):
    """«Принять все» сильнее простого «Принять», оно сильнее «OK», отказ и чужие кнопки не берутся."""
    ranks = {text: words['rank'] for text, words in zip(texts, read_words(*texts), strict=True)}
    assert ranks == dict.fromkeys(texts, expected)


def test_window_about_cookies():
    """Окно узнаётся по словам о куках, рассылка и уведомления это не оно."""
    cookies, newsletter, push = read_words(
        'We and our 812 partners use cookies',
        'Get our newsletter. See our Privacy Policy',
        'Dürfen wir dir Benachrichtigungen schicken? Datenschutz',
    )
    assert cookies['topic']
    assert not cookies['other']
    assert newsletter['other']
    assert push['other']


def test_words_that_close_windows():
    """Окно закрывает «Не сейчас» и крестик, а не «Подписаться» и не «Закрытый клуб»."""
    closing = ('×', 'No thanks', 'Nicht jetzt', 'Non merci', 'Ahora no', 'Не сейчас', '閉じる')
    others = ('Subscribe', 'Allow', 'Closed club', 'No limits', 'Yes', 'Nichts verpassen', 'Нет слов')
    assert [words['close'] for words in read_words(*closing)] == [True] * len(closing)
    assert [words['close'] for words in read_words(*others)] == [False] * len(others)
    marks = ('modal-close', 'icon closeButton', 'Schließen', 'enclosed', 'closed', 'disclose')
    assert [words['marks'] for words in read_words(*marks)] == [True, True, True, False, False, False]


@pytest.mark.parametrize('name', sorted(
    name
    for name, value in vars(constants).items()
    if name.endswith('_PATTERN') and isinstance(value, str)
))
def test_pattern_finds_no_empty_text(name: str):
    """Пустой кусок в списке слов нашёл бы всё подряд."""
    assert not re.search(getattr(constants, name), '', re.IGNORECASE)
