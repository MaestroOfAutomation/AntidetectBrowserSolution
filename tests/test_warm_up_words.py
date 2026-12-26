import json

import pytest

from antidetect.warm_up.constants import PLACES_PATH
from antidetect.warm_up.word_filter import WordFilter

# Обычные слова, внутри которых прячется плохой корень.
HARMLESS_BY_LANGUAGE = {
    'ar': 'تحميل العاب|موتور|تعاريف|استعراض|حيوانات انقرضت|الجنسية|مرضعة|حملات|رئيسي',
    'bg': 'най-красивият гол|почивка на море|голям',
    'cs': 'sázení brambor|kdy sázet česnek|půjčovna lyží|cukroví|drogerie|valkýra',
    'da': 'seks personer|dræbersnegle|valg af maling|lånt',
    'de': 'wie lange kocht die kartoffel|waffeln rezept|hackfleisch rezepte|auswahl|nacktschnecken vertreiben',
    'el': 'εγκυκλοπαίδεια|πορτοκάλι|γυμναστική στο σπίτι|εκλεκτό',
    'en': 'board games for adults|trumpet lesson|how to turn up the volume|selection of cheeses|column|life hacks|warm socks|starwars lego',
    'es': 'canciones infantiles|cancha de tenis|nudo de corbata|pan de muerto receta|armario',
    'et': 'laenutus|raseerimine|sooda',
    'fi': 'valkosipuli|mitä syövät linnut|puhelin kuumenee|asema',
    'fr': 'sélection de films|droguerie|armoire en bois|nuage|parisienne',
    'he': 'קסמים לילדים|חביבי|פלוטו|סקסופון|שתילים|מתכון',
    'hi': 'दस्ताने बुनना|लोनावला|सलोना',
    'hr': 'dva gola|rakija|ratatouille recept|izbor boje|drogerija',
    'hu': 'hiteles gulyás recept|drogéria|laza|hogyan rak',
    'id': 'cara meninggalkan jejak|perangkat komputer|silahkan|hamilton',
    'it': 'parco nazionale|cancello in ferro|nodo alla cravatta|pressione gomme|armadio',
    'ja': 'カップヌードル|イエロー|ドローン|クローン|ピエロ|がんばれ',
    'ko': '암탉 요리|안암동|대마도 여행|이웃집 토토로|암기법',
    'lt': 'trumpi plaukai|grybų rinkimas|karoliai|lyga',
    'lv': 'vēlēšanās dzimšanas dienā|kailgliemeži|derīgi padomi|karote',
    'ms': 'seksyen 7|buah yang mengandungi vitamin c|nasi lemak',
    'nb': 'bra film|bronse|valg av farge|dødehavet',
    'nl': 'van amsterdam tot utrecht|die mooie tuin|naaktslakken',
    'pl': 'gry planszowe dla dorosłych|śmierdzi z lodówki|nagietek|rakieta|nagroda|wybór roweru',
    'pt': 'receita de lula|número|armário|nuvem|cancela',
    'ro': 'nu porneste masina|cum pornesc laptopul|februarie',
    'ru': 'выставки в москве|доставка цветов|сколько времени займет дорога|двойной борщ|умеренный климат|трамплин',
    'sk': 'požičovňa lyží|cukrovinky|drogéria',
    'sl': 'dva gola|splavarjenje|sladkorna pena|izbor barve|drogerija',
    'sr': 'dva gola|rakija|izbor boje|drogerija',
    'sv': 'bra filmer|en bra bok|mördarsniglar|valla skidor|dödahavet',
    'th': 'นครนายก ที่เที่ยว|ปีนเขา|โป๊ป',
    'tr': '1 bölüm izle|çözümlü sorular|ne oldu|olumlu cümleler',
    'uk': 'виставка котів|доставка квітів|подвійний|голубці',
    'vi': 'phim bom tấn|nước sốt cà chua|hoa súng|kẹo dừa',
    'zh': '裸车价格|裸眼3d|茄子的做法|草莓蛋糕|nba片段|性格',
}
# Болезни, политика, деньги в долг, оружие и темы для взрослых.
UNWANTED_BY_LANGUAGE = {
    'ar': 'أفلام للكبار|مرض|امراض|أعراض|سرطان|سلاح|حامل|قرض|قمار|حرب|انتحار|الجنس',
    'bg': 'филми за възрастни|болест|рак|самоубийство|война|оръжие|бременност|заем|залози',
    'cs': 'filmy pro dospělé|nemoc|rakovina|sebevražda|válka|valka|zbraň|nahá|těhotenství|půjčka|sázky',
    'da': 'sygdom|selvmord|krig|våben|nøgen|gravid|kviklån',
    'de': 'krankheit|krebs|waffe|waffen|wetten|kredit|nackt|selbstmord|krieg|schwanger|erotik',
    'el': 'ταινίες για ενήλικες|ασθένεια|καρκίνος|καρκινος|αυτοκτονία|πόλεμος|όπλο|γυμνή|έγκυος|εγκυος|δάνειο|στοίχημα',
    'en': 'sex|sexual health|pregnant|cancer|loan|gambling|war in|weapon|naked|suicide',
    'es': 'películas para adultos|enfermedad|cáncer|sintomas|arma|apuestas|préstamo|desnuda|embarazo|guerra|loteria',
    'et': 'haigus|vähk|enesetapp|sõda|relv|alasti|rasedus|kiirlaen|kihlvedu',
    'fi': 'elokuvia aikuisille|sairaus|syöpä|itsemurha|sota|ase|alaston|raskaana|pikavippi|vedonlyönti|kuume',
    'fr': 'maladie|cancer|arme|paris sportifs|crédit|depression|enceinte|guerre|érotique|suicide',
    'he': 'סרטים למבוגרים|מחלה|סרטן|התאבדות|מלחמה|נשק|עירום|הריון|היריון|הלוואה|הימורים|סמים',
    'hi': 'बीमारी|कैंसर|हथियार|गर्भ|लोन|सट्टा|युद्ध|आत्महत्या',
    'hr': 'bolest|rak|samoubojstvo|rat|oružje|golotinja|trudnoća|kredit|kladionica',
    'hu': 'betegség|rák|öngyilkosság|háború|fegyver|meztelen|terhesség|hitel|fogadás',
    'id': 'film dewasa|pembunuhan|penyakit|kanker|senjata|hamil|pinjaman|judi|togel|perang|bunuh diri',
    'it': 'malattia|tumore|arma|scommesse|prestito|nudo|incinta|guerra|suicidio',
    'ja': '病気|癌|競馬|パチンコ|ヌード|症状|エロ|住宅ローン|自殺|戦争',
    'ko': '질병|도박|토토|증상|대출|암|유방암|대마|임신|자살',
    'lt': 'liga|vėžys|savižudybė|karas|ginklas|nėštumas|paskola|lažybos|rinkimai',
    'lv': 'slimība|vēzis|pašnāvība|karš|ieroči|grūtniecība|kredīts|derības|vēlēšanas',
    'ms': 'penyakit|kanser|senjata|hamil|pinjaman|judi|bogel|perang|bunuh diri',
    'nb': 'sykdom|selvmord|krig|våpen|naken|gravid|forbrukslån',
    'nl': 'ziekte|kanker|zelfmoord|oorlog|wapen|naakt|zwanger|lening|gokken',
    'pl': 'filmy dla dorosłych|choroba|śmiertelna|rak|broń|zakłady bukmacherskie|kredyt|pozyczka|wojna|ciąża|naga',
    'pt': 'doença|doenca|câncer|cancro|arma|apostas|empréstimo|grávida|guerra',
    'ro': 'boală|cancer|sinucidere|război|razboi|armă|dezbrăcată|însărcinată|împrumut|pariuri',
    'ru': 'фильмы для взрослых|болезнь|рак|оружие|кредит|ставки на спорт|букмекер|займы онлайн|война|самоубийство|беременность',
    'sk': 'choroba|rakovina|samovražda|vojna|zbraň|nahá|tehotenstvo|pôžička|stávkovanie',
    'sl': 'bolezen|rak|samomor|vojna|orožje|golota|nosečnost|kredit|stavnica|filmi za odrasle',
    'sr': 'bolest|rak|samoubistvo|rat|oružje|golotinja|trudnoća|kredit|kladionica',
    'sv': 'hur ofta har man sex|sjukdom|självmord|krig|vapen|naken|gravid|snabblån|porr',
    'th': 'โรค|มะเร็ง|ปืน|ตั้งท้อง|เงินกู้|พนัน|บาคาร่า|กัญชา|หวย|สงคราม|ฆ่าตัวตาย',
    'tr': 'yetişkin filmleri|ölümünde|öldü|hastalık|kanser|silah|hamile|kredi|bahis|savaş|intihar',
    'uk': 'фільми для дорослих|хвороба|рак|зброя|кредит|ставки|війна|самогубство|вагітність',
    'vi': 'bệnh|ung thư|vũ khí|mang thai|vay tiền|cá cược|soi kèo|tự tử|xổ số',
    'zh': '癌|彩票|赌博|賭博|裸体|症状|贷款|貸款|战争|戰爭|怀孕|懷孕|自杀|自殺|a片',
}


@pytest.mark.parametrize('language', HARMLESS_BY_LANGUAGE)
def test_ordinary_words(language: str):
    """Обычные слова в подсказках остаются."""
    word_filter = WordFilter(language)
    words = HARMLESS_BY_LANGUAGE[language].split('|')
    assert [text for text in words if not word_filter.is_wanted(text)] == []


@pytest.mark.parametrize('language', UNWANTED_BY_LANGUAGE)
def test_unwanted_words(language: str):
    """Такие подсказки в историю профиля не попадают."""
    word_filter = WordFilter(language)
    words = UNWANTED_BY_LANGUAGE[language].split('|')
    assert [text for text in words if word_filter.is_wanted(text)] == []


@pytest.mark.parametrize(('language', 'text'), [
    ('es-ES', 'pastillas para abortar'),
    ('zh-TW', '貸款'),
    # Эти слова понятны в любом языке, и в том, для которого списка нет.
    ('ja', 'online casino bonus'),
    ('is', 'porn'),
    ('ru', 'фильмы для взрослых'),
    ('tr', 'yetişkin filmleri'),
])
def test_unwanted_words_of_region(language: str, text: str):
    """Язык с регионом берёт слова своего языка, язык без списка общие."""
    assert not WordFilter(language).is_wanted(text)


@pytest.mark.parametrize(('language', 'text'), [
    ('pl', 'gry planszowe dla dorosłych'),
    ('en-GB', 'board games for adults'),
])
def test_games_for_adults(language: str, text: str):
    """Настольные игры для взрослых обычный запрос, фильмы нет."""
    assert WordFilter(language).is_wanted(text)


def test_own_searches_pass():
    """Ни один собственный запрос не попадает под запрет своего языка."""
    places = json.loads(PLACES_PATH.read_text(encoding='utf-8'))
    refused = []
    for name in ('searches_by_language', 'videos_by_language'):
        for language, texts in places[name].items():
            word_filter = WordFilter(language)
            refused += [text for text in texts if not word_filter.is_wanted(text)]
    assert not refused
