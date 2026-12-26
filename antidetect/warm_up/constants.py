from pathlib import Path

from antidetect.warm_up.page_structures import SearchEngine

PLACES_PATH = Path(__file__).with_name('places.json')
UNWANTED_WORDS_PATH = Path(__file__).with_name('unwanted_words.json')
SPARE_LANGUAGE = 'en'
SITE_URL = 'https://{host}/'
# Google offers other searches for 'how to cook s' than for 'how to cook b'.
LATIN_LETTERS = 'abcdefghijklmnoprstuvw'
LETTERS_BY_LANGUAGE: dict[str, str] = {
    'ru': 'абвгдежзиклмнопрстуфхцчшэ',
    'uk': 'абвгдежзиклмнопрстуфхцчшю',
    'bg': 'абвгдежзиклмнопрстуфхцчш',
    'sr': 'abcdefghijklmnoprstuvz',
    'el': 'αβγδεζηθικλμνοπρστυφχψω',
    'ja': 'あいうえおかきくけこさしすせそたちつてとなにはひふへほまみむめもやゆよ',
    'th': 'กขคจชดตทนบปผพมยรลวสห',
    'he': 'אבגדהוזחטיכלמנסעפצקרשת',
    'ar': 'ابتجحخدرزسشصطعغفقكلمنهوي',
    'hi': 'अआइउकखगघचजटडतदनपबभमयरलवसह',
    'ko': '',
    'zh': '',
}

START_URLS: frozenset[str] = frozenset({
    'about:blank',
    'chrome://new-tab-page/',
    'chrome://newtab/',
})
SEARCH_ENGINES: tuple[SearchEngine, ...] = (
    SearchEngine(
        name='Google',
        url='https://www.google.com/',
        host_pattern=r'(?:^|\.)google(?:\.\w{2,3}){1,2}$',
        entry='textarea[name="q"], input[name="q"]:not([type="hidden"])',
        suggestions='[role="listbox"] [role="option"]',
        # The addresses of the results are hidden: '/goto?url=CAES…'.
        results='#rso a:has(h3)',
        questions='.related-question-pair [role="button"]',
        # The numbers of the next pages lie beside the related searches: '/search?q=…&start=10'.
        related='#botstuff a[href^="/search?"]:not([href*="start="])',
    ),
    SearchEngine(
        name='Bing',
        url='https://www.bing.com/',
        host_pattern=r'(?:^|\.)bing\.com$',
        entry='#sb_form_q',
        suggestions='#sa_ul [role="option"]',
        results='#b_results > .b_algo h2 a',
        questions='',
        related='#b_context .b_rs a, #b_results .b_rs a',
    ),
    SearchEngine(
        name='DuckDuckGo',
        url='https://duckduckgo.com/',
        host_pattern=r'(?:^|\.)duckduckgo\.com$',
        entry='textarea[name="q"], input[name="q"]:not([type="hidden"])',
        suggestions='[role="listbox"] [role="option"]',
        results='[data-testid="result"] [data-testid="result-title-a"]',
        questions='',
        related='',
    ),
)
# 'https://www.google.com/sorry/index?continue=…' asks for a captcha.
BLOCKED_SEARCH_PATTERN = r'//[^/]*google\.[^/]+/sorry/'
# The ads of Google lie in '#tads', '#tadsb' and '#bottomads', outside of '#rso'. A result says its
# address above the title: 'https://www.chefkoch.de › rezepte', a video of YouTube or Instagram
# '29K+ views · 1 year ago'.
RESULTS_JS = """selector => [...document.querySelectorAll(selector)]
  .filter(link => link.checkVisibility() && link.getBoundingClientRect().height > 8)
  .filter(link => !link.closest('#tads, #tadsb, #bottomads, .b_ad, [data-text-ad]'))
  .slice(0, 12)"""
RESULT_PLACES_JS = """links => links.map(link => {
  const box = link.closest('.MjjYud, .g, .b_algo, [data-testid="result"]') || link;
  const place = box.querySelector('cite, .b_attribution, [data-testid="result-extras-url-link"]');
  return (place ? place.innerText : link.host).trim().slice(0, 200);
})"""
# Sites that show a guest their login only, videos and files.
LEFT_OUT_RESULT_PATTERN = (
    r'\b(?:facebook|instagram|linkedin|pinterest|tiktok|threads|snapchat|whatsapp|t|x|twitter)'
    r'\.(?:\w{2,3}\.)?\w{2,3}\b|\byoutube\.com\b|\byoutu\.be\b|\bplay\.google\.com\b|'
    r'\bapps\.apple\.com\b|\bgoogle\.(?:\w{2,3}\.)?\w{2,3}\b|'
    r'\.(?:pdf|docx?|xlsx?|pptx?|zip|apk|exe|dmg)\b'
)

# A Chinese or Japanese text has no spaces, two signs take the time of a word: '夕食' is 'dinner'.
SIGHT_JS = """() => {
  let root = document.scrollingElement || document.documentElement;
  // The page of a web app stays as high as the window, a box inside of it scrolls.
  if (root.scrollHeight < innerHeight + 40) {
    let e = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
    for (; e; e = e.parentElement) {
      const isLong = e.scrollHeight > e.clientHeight + 40;
      if (isLong && /auto|scroll/.test(getComputedStyle(e).overflowY)) {
        root = e;
        break;
      }
    }
  }
  let words = 0;
  const parts = 'p, li, h1, h2, h3, h4, dd, td, blockquote, figcaption';
  for (const e of document.querySelectorAll(parts)) {
    const box = e.getBoundingClientRect();
    if (box.bottom < 0 || box.top > innerHeight || !box.width || e.querySelector('p, li')) continue;
    const text = e.innerText || '';
    const signs = text.match(/[\\u0e00-\\u0e7f\\u3040-\\u30ff\\u3400-\\u9fff\\uac00-\\ud7af]/g);
    words += signs ? signs.length / 2 : text.split(/\\s+/).filter(Boolean).length;
  }
  return [Math.round(words), root.scrollTop, innerHeight, root.scrollHeight, innerWidth];
}"""
# A list with a scroll bar of its own takes the wheel from the page of a site.
WHEEL_POINT_JS = """() => {
  for (const share of [0.5, 0.35, 0.65, 0.2, 0.8]) {
    const point = [innerWidth * share, innerHeight * 0.55];
    let e = document.elementFromPoint(...point);
    let holds = false;
    for (; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
      const style = getComputedStyle(e);
      holds ||= e.localName === 'iframe' || /auto|scroll/.test(style.overflowY)
        && e.scrollHeight > e.clientHeight + 1;
    }
    if (!holds) return point;
  }
  return null;
}"""

LINKS_JS = """() => [...document.querySelectorAll('a[href]')].filter(link => {
  const box = link.getBoundingClientRect();
  return box.width > 24 && box.height > 10 && box.bottom > 0 && box.top < innerHeight * 2
    && box.left >= 0 && box.right <= innerWidth + 1
    && link.checkVisibility({opacityProperty: true, visibilityProperty: true});
}).slice(0, 400)"""
# A whole site can lie in a box 'has-sponsorship': an ad has few links.
LINK_FACTS_JS = """links => links.map(link => {
  const marks = [link.id, link.className, link.rel, link.getAttribute('role'), link.dataset.testid];
  const menu = link.closest(`header, nav, footer, aside, [role=navigation], [role=banner],
    [role=contentinfo]`);
  const ad = link.closest(`ins.adsbygoogle, [id^="google_ads"], [id*="taboola"], [id*="outbrain"],
    [class*="taboola" i], [class*="outbrain" i], [class*="sponsor" i], [class*="advert" i],
    [class*="promoted" i], [data-ad], [data-ad-slot], [data-adservice-param],
    [aria-label*="advert" i]`);
  return [
    link.href,
    (link.innerText || link.getAttribute('aria-label') || link.title || '').trim().slice(0, 200),
    marks.filter(word => typeof word === 'string').join(' '),
    link.hasAttribute('download'),
    !!menu,
    !!ad && ad.querySelectorAll('a[href]').length < 12,
  ];
})"""
LINK_AT_JS = '(links, index) => links[index]'
# '/logout', '/cart/add?id=7' and '/file.zip': a warm-up reads and changes nothing on a site.
UNSAFE_LINK_PATTERN = (
    r'log.?in|log.?out|log.?off|sign.?in|sign.?up|sign.?out|regist|account|password|passwor[dt]|'
    r'\bauth|\bsso\b|oauth|cart\b|basket|\bbag\b|checkout|\bbuy\b|purchase|payment|\bpay\b|\border'
    r's?\b|add.?to|wish.?list|favou?rit|book.?now|\bbooking\b|reserv|subscri|newsletter|donat|'
    r'\bvote\b|\blike\b|\bfollow\b|\bshare\b|sharer|\bprint\b|delete|remove|\bedit\b|\bpost.?new|'
    r'\bcreate\b|submit|upload|download|install|\bapp.?store|play\.google|contact|feedback|report|'
    r'\badmin\b|wp-login|wp-admin|unsub|preferences|consent|cookie|\baction=|\bdo=|\bcmd=|token=|'
    r'anmeld|abmeld|einloggen|ausloggen|registrier|konto|passwort|warenkorb|einkaufswagen|kasse|'
    r'kaufen|bestell|merkzettel|merkliste|wunschliste|abonn|spenden|herunterladen|löschen|'
    r'connexion|d[ée]connexion|inscri|compte|panier|acheter|commande|t[ée]l[ée]charg|supprim|'
    r'iniciar.?sesi|cerrar.?sesi|cuenta|carrito|cesta|comprar|pedido|suscri|descarg|eliminar|'
    r'accedi|accesso|esci\b|carrello|acquist|ordine|iscri|scarica|elimina|'
    r'entrar|sair\b|conta\b|carrinho|assin|baixar|excluir|'
    r'inlog|uitlog|winkelwagen|winkelmand|bestel|kopen|aanmeld|verwijder|'
    r'zaloguj|wyloguj|logowanie|rejestr|koszyk|kup\b|zam[óo]w|pobierz|usu[ńn]|'
    r'войти|вход\b|выйти|выход\b|регистр|корзин|купить|заказ|оформ|подпис|скачать|удалить|кабинет|'
    r'увійти|вийти|реєстр|кошик|купити|замов|підпис|завантаж|видалити|'
    r'giri[şs]|[çc][ıi]k[ıi][şs]|[üu]ye|sepet|sat[ıi]n|sipari[şs]|indir\b|'
    r'p[řr]ihl[áa][šs]|odhl[áa]s|ko[šs][íi]k|koupit|objedn|st[áa]hnout|'
    r'ログイン|ログアウト|会員|登録|カート|購入|注文|ダウンロード|로그인|로그아웃|회원|장바구니|구매|주문|다운로드|'
    r'登录|登錄|登入|注册|註冊|购物车|購物車|购买|購買|下单|下載|下载'
)
UNSAFE_HOST_PATTERN = (
    r'^(?:abo|shop|store|login|accounts?|my|mein|konto|jobs?|karriere|careers?|tickets?|pay|'
    r'checkout|support|help|hilfe|auth|sso|id|api|cdn|static|img|images|media|feeds?|rss|ads?)\.'
)
FILE_PATH_PATTERN = (
    r'\.(?:pdf|docx?|xlsx?|pptx?|odt|csv|zip|rar|7z|gz|tar|exe|msi|dmg|pkg|deb|rpm|apk|ipa|iso|torrent'
    r'|mp3|mp4|m4a|avi|mov|mkv|wav|jpe?g|png|gif|webp|svg|bmp|ics|epub|xml|rss|json)$'
)

SPACELESS_PATTERN = r'[\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]'

# 'Just a moment…' of Cloudflare, DataDome, HUMAN and the captcha of Google.
CHALLENGE_JS = """() => {
  const words = (document.body?.innerText || '').split(/\\s+/).length;
  if (words > 220) return '';
  const frames = [...document.querySelectorAll('iframe')].map(frame => frame.src).join(' ');
  const parts = '#challenge-form, #challenge-running, #challenge-error-text, .cf-turnstile, '
    + '#cf-wrapper, #px-captcha, #captcha-form, #sec-if-cpt-container, #captcha-container, '
    + 'script[src*="/cdn-cgi/challenge-platform/"][src*="orchestrate"], '
    + 'script[src*="captcha-delivery.com"], [id^="cf-chl"], .anomaly-modal__title';
  const hosts = ['challenges.cloudflare.com', 'captcha-delivery.com', 'hcaptcha.com',
    'arkoselabs.com', 'recaptcha'];
  if (hosts.some(host => frames.includes(host)) || document.querySelector(parts)) return 'captcha';
  const titles = ['access denied', 'access to this page has been denied', 'attention required',
    'pardon our interruption', 'robot check', '403 forbidden', 'you have been blocked'];
  const title = document.title.trim().toLowerCase();
  return titles.some(start => title.startsWith(start)) ? 'refusal' : '';
}"""

# Buttons of the usual consent windows, 'accept all' of each.
CONSENT_SELECTORS: tuple[str, ...] = (
    '#L2AGLb',
    '#bnp_btn_accept',
    '#onetrust-accept-btn-handler',
    '#accept-recommended-btn-handler',
    '#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll',
    '#CybotCookiebotDialogBodyButtonAccept',
    '#didomi-notice-agree-button',
    '.qc-cmp2-summary-buttons button[mode="primary"]',
    '[data-testid="uc-accept-all-button"]',
    '#uc-btn-accept-banner',
    'button#accept.accept.uc-accept-button',
    'button.sp_choice_type_11',
    '#truste-consent-button',
    '.trustarc-agree-btn',
    '.osano-cm-accept-all',
    '.cky-btn-accept',
    '.cmplz-btn.cmplz-accept',
    '.cc-btn.cc-allow',
    '#axeptio_btn_acceptAll',
    '.fc-cta-consent',
    '.iubenda-cs-accept-btn',
    '#cmpwelcomebtnyes a',
    '#cmpbntyestxt',
    '.cmpboxbtnyes',
    '#tarteaucitronPersonalize2',
    '#tarteaucitronAllAllowed',
    '#ccc-recommended-settings',
    '#shopify-pc__banner__btn-accept',
    '#sp-cc-accept',
    '#gdpr-banner-accept',
    '[data-cookiefirst-action="accept"]',
    '.ch2-allow-all-btn',
    '[data-tid="banner-accept"]',
    '#wt-cli-accept-all-btn',
    '#cookie_action_close_header',
    '.coi-banner__accept',
    '[data-cookie-accept-all]',
    '.brlbs-btn-accept-all',
    '.cm-btn-accept-all',
    '#popin_tc_privacy_button_2',
    '#footer_tc_privacy_button_2',
    '[data-hook="ccsu-banner-accept-all"]',
    'ytd-consent-bump-v2-lightbox .eom-buttons ytd-button-renderer:last-of-type button',
)
# 'Accept all cookies', 'Allen Zwecken zustimmen', 'Tout accepter & continuer'.
CONSENT_ACCEPT_PATTERN = (
    r'accept|\bagree|\ballow|\bconsent|\benable all|akzept|zustimm|einverstanden|annehmen|zulassen|'
    r'erlauben|accepte|autoriser|j.accept|acept|permitir|permite|consentir|estoy de acuerdo|aceit|'
    r'concord|accett|acconsent|consenti|autorizz|akkoord|accepteer|toestaan|akceptuj|zgadzam|'
    r'wyrażam zgodę|zezw[oó]l|przejd[źz] do serwisu|приня|принимаю|разреши|соглас|прийня|приймаю|'
    r'дозвол|погодж|погод(?:ити|жуюсь)|kabul|onayl|[iİ]zin ver|p[řr]ijm|p[řr]ijím|souhlas|povol|'
    r'prija[ťt]|prijím|súhlas|de acord|elfogad|enged[ée]lyez|hozz[áa]j[áa]rul|godk[äa]n|tillåt|'
    r'godkend|tillad|godta|aksepter|tillat|samtykk|hyväks|\bsalli|αποδοχ|αποδ[έε]χ|συμφων|επιτρ|'
    r'同意|許可|承諾|承認|受け入れ|동의|수락|허용|接受|允许|允許|chấp nhận|đồng ý|cho phép|'
    r'terima|setuju|izinkan|ยอมรับ|อนุญาต|قبول|موافق|أوافق|السماح|אישור|אשר|מסכי|קבל|स्वीकार|सहमत|приема|приеми|'
    r'съгласен|prihva|slažem|strinjam|sprejm|dovoli|nõustu|\bluba\b|piekrī|atļaut|sutink|leisti'
)
# 'Accept only necessary cookies', 'Einstellungen', 'Continuer sans accepter'.
CONSENT_REFUSAL_PATTERN = (
    r'necess|essential|required|select|\bonly\b|\bnot?\b|don.t|disagree|without|manage|setting|'
    r'prefer|choice|option|reject|refus|declin|\bdeny|notwendig|erforderlich|essenziell|auswahl|'
    r'\bnur\b|\bohne|nicht|einstellung|ablehn|nécessaire|essentiel|sélection|param[èe]tr|sans|'
    r'uniquement|necesari|esencial|selecci|configur|rechaz|\bs[oó]lo\b|\bsin\b|necess[áa]ri|'
    r'essenciais|apenas|rejeit|recus|\bsem\b|essenzial|selezion|rifiut|\bsenza\b|noodzakelijk|'
    r'selectie|alleen|weiger|zonder|niezb[ęe]dn|wybran|tylko|odrzu|\bbez\b|ustawie|необходим|'
    r'только|выбранн|отклон|\bбез\b|\bне\b|настро|необхідн|тільки|лише|обран|відхил|налашт|'
    r'zorunlu|gerekli|yaln[ıi]z|reddet|olmadan|ayarlar|nezbytn|vybran|pouze|odm[íi]t|nastaven|'
    r'nevyhnutn|\biba\b|necesare|doar|respinge|setări|szükséges|csak|elutas[íi]t|beáll[íi]t|'
    r'nödvändiga|endast|avvisa|inställning|nødvendige|kun |afvis|avvis|indstilling|innstilling|'
    r'välttämätt|\bvain\b|hylk|asetuk|απαραίτητ|μόνο|απόρριψ|ρυθμίσ|必要|のみ|拒否|設定|しない|'
    r'필수|거부|설정|안 함|仅|僅|拒绝|拒絕|设置|設置|必需|không|cần thiết|chỉ|từ chối|cài đặt|'
    r'hanya|tolak|perlu|tidak|pengaturan|เฉพาะ|ปฏิเสธ|จำเป็น|ตั้งค่า|الضرورية|رفض|فقط|إعدادات|הכרחי|'
    r'דחה|בלבד|הגדרות|केवल|अस्वीकार|आवश्यक|सेटिंग|само|отхвърл|samo|odbij|zavrni|nužn|ainult|'
    r'keeldu|tikai|noraid|\btik\b|atmest'
)
CONSENT_ALL_PATTERN = (
    r'\ball\b|\ballen?\b|\balles\b|\btout|\btous\b|\btod[oa]s?\b|\btudo\b|\btutt[oi]\b|wszystk|'
    r'\bвс[её]|\bвсі|\bвсички|t[üu]m[üu]|hepsi|\bvše|všetk|\btoate|összes|mind(?:et|ent)|\balla\b|'
    r'\ballt\b|kaikk|όλ[αω]|すべて|全|모두|전체|所有|tất cả|semua|ทั้งหมด|الكل|הכל|सभी|'
    r'\bsve\b|\bvse\b|kõik|visus|visas'
)
# 'OK', 'Got it' and 'Verstanden' of a window that gives no choice.
CONSENT_PLAIN_PATTERN = (
    r'(?:ok(?:ay|ej)?[,!]? )?'
    r'(?:ok(?:ay|ej)?|got it|that.?s (?:ok|fine)|(?:i )?understand|understood|continue|sounds good|'
    r'yes|close|verstanden|weiter|in ordnung|alles klar|schlie(?:ß|ss)en|continuer|compris|'
    r'd.accord|j.ai compris|je comprends|pour moi|fermer|entendido|vale|de acuerdo|continuar|'
    r'cerrar|entendi|(?:estou )?ciente|prosseguir|fechar|ho capito|va bene|d.accordo|continua|'
    r'chiudi|begrepen|ik snap het|prima|doorgaan|sluiten|'
    r'rozumiem|w porządku|zgoda|zamknij|хорошо|понятно|ясно|ок|окей|продолжить|закрыть|зрозуміло|'
    r'добре|закрити|'
    r'anlad[ıi]m|tamam|kapat|rozum[íi]m|v po[řr]ádku|zav[řr][íi]t|rozumiem|zavrie[ťt]|am înțeles|'
    r'închide|rendben|értem|bez[áa]r|jag förstår|stäng|forstået|luk|jeg forstår|lukk|selvä|'
    r'ymmärrän|sulje|εντάξει|κατάλαβα|κλείσιμο|了解|閉じる|확인|닫기|好的|知道了|关闭|關閉|đóng|'
    r'mengerti|tutup|ตกลง|ปิด|حسنا|إغلاق|הבנתי|סגור|ठीक है|разбрах|u redu|v redu|razumem|razumijem|'
    r'selge|sapratu|supratau)'
)
CONSENT_TOPIC_PATTERN = (
    r'cookie|consent|gdpr|dsgvo|privacy|personal data|datenschutz|einwilligung|'
    r'données personnelles|vie privée|traceurs|privacidad|datos personales|privacidade|'
    r'dados pessoais|riservatezza|'
    r'dati personali|persoonsgegevens|prywatno|danych osobowych|\bкук|персональн|конфиденциальн|'
    r'конфіденційн|çerez|kişisel veri|gizlilik|osobních údajů|osobných údajov|datele personale|'
    r'sütik?|adatvéd|adatkezel|kakor|personuppgifter|personoplysninger|informasjonskapsl|personvern|'
    r'eväste|henkilötie|προσωπικών δεδομένων|απόρρητ|クッキー|個人情報|プライバシー|쿠키|개인정보|'
    r'隐私|隱私|个人信息|quyền riêng tư|privasi|คุกกี้|ملفات تعريف الارتباط|الخصوصية|'
    r'עוגיות|פרטיות|कुकी|'
    r'गोपनीयता|бисквитк|kolačić|piškot|küpsis|sīkdat|slapuk'
)
# 'Allow notifications?' and 'Get our newsletter' name the privacy policy too.
CONSENT_OTHER_PATTERN = (
    r'notif|benachrichtigung|\bpush\b|newsletter|уведомл|сповіщ|bildirim|powiadom|oznámen|'
    r'értesít|aviseringar|meddelelser|varslinger|ilmoituks|ειδοποι|通知|お知らせ|알림|thông báo|'
    r'แจ้งเตือน|إشعار|התראות|सूचना|известия|obavijesti|obvestil'
)
# '\b' of JavaScript knows Latin letters only: /\bвсе/u finds nothing in 'Принять все'.
WORD_EDGE_JS = (
    r'(?:(?<=[\p{L}\p{M}\p{N}_])(?![\p{L}\p{M}\p{N}_])|'
    r'(?<![\p{L}\p{M}\p{N}_])(?=[\p{L}\p{M}\p{N}_]))'
)
CONSENT_PATTERNS_JS: tuple[str, ...] = tuple(
    pattern.replace(r'\b', WORD_EDGE_JS)
    for pattern in (
        CONSENT_ACCEPT_PATTERN,
        CONSENT_REFUSAL_PATTERN,
        CONSENT_ALL_PATTERN,
        CONSENT_TOPIC_PATTERN,
        CONSENT_OTHER_PATTERN,
        CONSENT_PLAIN_PATTERN,
    )
)
# Sourcepoint, Quantcast and others draw their window in a frame: 'index.html?message_id=1234'.
CONSENT_FRAME_PATTERN = (
    r'message_id=|consent|cookie|\bcmp\b|gdpr|privacy-mgmt|sourcepoint|quantcast|trustarc|truste\.|'
    r'didomi|iubenda|privacy'
)
# 'www.nu.nl' sends a new guest to 'myprivacy.dpgmedia.nl/consent' first, 'www.derstandard.at' to
# '/consent/tcf/'.
CONSENT_PAGE_PATTERN = (
    r'https?://(?:(?:consent|myprivacy|privacy|cookies?|guce)\.[^/]+/|[^/]+/consent\b)'
)
# Usercentrics and Axeptio draw their window in a shadow root of the site.
CONSENT_JS = """([selectors, words, isWholePage]) => {
  const hosts = [...document.querySelectorAll('*')].filter(e => e.shadowRoot);
  const roots = [document, ...hosts.map(host => host.shadowRoot)];
  const isShown = e => {
    const box = e.getBoundingClientRect();
    return box.width > 16 && box.height > 10 && !e.disabled
      && e.checkVisibility({opacityProperty: true, visibilityProperty: true});
  };
  // The window of Google lies over that of CookieYes on some sites.
  const isReached = button => {
    const box = button.getBoundingClientRect();
    const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
    return button.contains(button.getRootNode().elementFromPoint(x, y));
  };
  let covered = null;
  for (const selector of selectors) for (const root of roots) {
    const buttons = [...root.querySelectorAll(selector)].filter(isShown);
    const button = buttons.find(isReached);
    if (button) return button;
    covered ??= buttons[0];
  }
  const [accept, refusal, all, topic, other] = words.slice(0, 5)
    .map(word => new RegExp(word, 'iu'));
  const plain = new RegExp(`^${words[5]}[.!»>→✓✔]*$`, 'iu');
  const isWindow = e => ['fixed', 'sticky'].includes(getComputedStyle(e).position)
    || e.matches('dialog, [role=dialog], [role=alertdialog], [aria-modal=true]');
  // 'By continuing you agree to our Privacy Policy' stands under the fields of a login.
  const fields = 'input:not([type=checkbox]):not([type=radio]):not([type=button])'
    + ':not([type=submit]):not([type=hidden]), textarea';
  const asksForCookies = box => {
    const text = (box.innerText || box.textContent).slice(0, 20000);
    return topic.test(text) && (/cookie/i.test(text) || !other.test(text))
      && ![...box.querySelectorAll(fields)].some(isShown);
  };
  // 'Accept all' of Ketch lies in a sticky box of its own inside of the window.
  const isAsked = (e, buttonRank) => {
    if (isWholePage) return asksForCookies(document.body);
    for (; e; e = e.parentElement || e.getRootNode().host) {
      if (!isWindow(e)) continue;
      if (asksForCookies(e)) return true;
      if (buttonRank < 2) return false;
    }
    return false;
  };
  const rank = text => {
    if (!text || text.length > 60 || refusal.test(text)) return 0;
    if (accept.test(text)) return all.test(text) ? 3 : 2;
    return plain.test(text) ? 1 : 0;
  };
  const parts = 'button, [role=button], a, input[type=button], input[type=submit]';
  let best = null;
  let bestRank = 0;
  for (const root of roots) for (const button of root.querySelectorAll(parts)) {
    const text = button.innerText || button.value || button.getAttribute('aria-label') || '';
    const buttonRank = rank(text.trim().replace(/\\s+/g, ' '));
    if (buttonRank <= bestRank || !isShown(button)) continue;
    if (isAsked(button, buttonRank)) [best, bestRank] = [button, buttonRank];
  }
  return best ?? covered;
}"""

# 'https://www.bbc.com/#google_vignette' is an ad of Google between a click and the next page.
FULL_PAGE_AD_MARK = '#google_vignette'
FULL_PAGE_AD_BUTTON = '#dismiss-button'
# 'No thanks', 'Nicht jetzt' and a cross close 'Get our newsletter' and 'Allow notifications?'.
CLOSE_WORDS_PATTERN = '|'.join((
    r'[×✕✖✗xх]|no|no,? thanks?(?: you)?|not (?:now|today|interested)|maybe later|later|close|'
    r'dismiss|skip|cancel|remind me later|(?:i.?ll )?do it later|'
    r'continue (?:reading|to (?:the )?(?:site|page))',
    r'nein,? danke|nein|nicht jetzt|jetzt nicht|(?:vielleicht )?später|schlie(?:ß|ss)en|abbrechen',
    r'non,? merci|non|(?:peut-être )?plus tard|pas maintenant|fermer|ignorer|annuler',
    r'no,? gracias|ahora no|(?:quizás )?m[áa]s tarde|cerrar|omitir|cancelar|no permitir',
    r'n[ãa]o,? obrigad[oa]|agora n[ãa]o|(?:talvez )?mais tarde|fechar|ignorar|depois',
    r'no,? grazie|non ora|(?:forse )?pi[ùu] tardi|chiudi|ignora|annulla',
    r'nee,? (?:bedankt|dank je)|nee|niet nu|(?:misschien )?later|sluiten|sluit|overslaan|annuleren',
    r'nie,? dzi[ęe]kuj[ęe]|nie|nie teraz|(?:może )?p[óo][źz]niej|zamknij|pomi[ńn]|anuluj',
    r'нет,? спасибо|нет|не сейчас|(?:напомнить )?позже|закрыть|пропустить|отмена|не разрешать',
    r'ні,? дякую|ні|не зараз|пізніше|закрити|пропустити|скасувати',
    r'hay[ıi]r,? te[şs]ekk[üu]rler|hay[ıi]r|[şs]imdi de[ğg]il|daha sonra|kapat|atla|vazge[çc]|'
    r'[iİ]ptal',
    r'ne,? d[ěe]kuji|ne|te[ďd] ne|pozd[ěe]ji|zav[řr][íi]t|zru[šs]it',
    r'nie,? [ďd]akujem|teraz nie|nesk[ôo]r|zavrie[ťt]|zru[šs]i[ťt]',
    r'nu,? mul[țt]umesc|nu acum|mai t[âa]rziu|[îi]nchide|anuleaz[ăa]',
    r'nem,? k[öo]sz[öo]n[öo]m|most nem|k[ée]s[őo]bb|bez[áa]r(?:[áa]s)?|m[ée]gse',
    r'nej,? tackt?|inte nu|senare|st[äa]ng|nej,? tak|ikke nu|senere|luk|nei,? takk|ikke n[åa]|lukk',
    r'ei,? kiitos|ei nyt|my[öo]hemmin|sulje|peruuta',
    r'όχι,? ευχαριστώ|όχι|όχι τώρα|αργότερα|κλείσιμο|ακύρωση',
    r'閉じる|いいえ|後で|あとで|今はしない|スキップ|キャンセル|許可しない',
    r'닫기|아니요|아니오|나중에|취소|건너뛰기|오늘 하루 보지 않기',
    r'关闭|關閉|不,?[谢謝谢]+|不用了|稍后|稍後|以后再说|取消|跳过|跳過|暂不|暫不',
    r'đóng|không,? cảm ơn|để sau|bỏ qua|hủy',
    r'tutup|tidak,? terima kasih|tidak|nanti(?: saja)?|lewati|batal',
    r'ปิด|ไม่,? ขอบคุณ|ภายหลัง|ข้าม|ยกเลิก',
    r'إغلاق|لا,? شكرا|ليس الآن|لاحقا|تخطي|إلغاء',
    r'סגור|סגירה|לא,? תודה|לא עכשיו|אחר כך|דלג|ביטול',
    r'बंद करें|नहीं,? धन्यवाद|अभी नहीं|बाद में|रद्द करें',
    r'затвори|не,? благодаря|по-късно|zatvori|ne,? hvala|kasnije|zapri|pozneje|odustani',
    r'sulge|ei,? aitäh|hiljem|aizvērt|nē,? paldies|vēlāk|uždaryti|ne,? ačiū|vėliau',
))
CLOSE_MARKS_PATTERN = (
    r'(?<![sn])close\b|\bclose(?![a-z]*d\b|st)|dismiss|schlie(?:ß|ss)en|fermer|cerrar|fechar|chiudi|'
    r'sluiten|zamknij|закрыть|закрити|kapat|zav[řr][íi]t|zavrie[ťt]|[îi]nchide|bez[áa]r|st[äa]ng|lukk|'
    r'sulje|κλείσιμο|閉じる|닫기|关闭|關閉|đóng|tutup|ปิด|إغلاق|סגור|затвори'
)
CLOSE_PATTERNS_JS: tuple[str, ...] = tuple(
    pattern.replace(r'\b', WORD_EDGE_JS)
    for pattern in (CLOSE_WORDS_PATTERN, CLOSE_MARKS_PATTERN)
)
# A window with a dark page of the site behind it holds the wheel and every click.
CLOSE_WINDOW_JS = """([wordsPattern, marksPattern, holdsPage, isFrame]) => {
  const isWindow = e => getComputedStyle(e).position === 'fixed'
    || e.matches('dialog, [role=dialog], [role=alertdialog], [aria-modal=true]');
  const findWindow = e => {
    if (isFrame) return document.body;
    while (e && !isWindow(e)) e = e.parentElement || e.getRootNode().host;
    return e;
  };
  const lookInto = (e, point) => {
    const inner = e?.shadowRoot?.elementFromPoint(...point);
    return inner && e.shadowRoot.contains(inner) ? lookInto(inner, point) : e;
  };
  const covers = [0.35, 0.5, 0.65].map(share => {
    const point = [innerWidth / 2, innerHeight * share];
    return lookInto(document.elementFromPoint(...point), point);
  }).filter(findWindow);
  if (!covers.length) return null;
  const text = findWindow(covers[0]).innerText || '';
  // 'Are you 18 or older?' needs an answer.
  if (/\\b(?:18|21)\\b(?!\\s?%)/.test(text)) return null;
  // The whole page of some sites stands in one fixed box, a window has the page behind it.
  if (!holdsPage && text.length * 2 > document.body.innerText.length) return null;
  const hosts = [...document.querySelectorAll('*')].filter(e => e.shadowRoot);
  const roots = [document, ...hosts.map(host => host.shadowRoot)];
  const isOnTop = (e, root) => {
    const box = e.getBoundingClientRect();
    if (box.width < 8 || box.height < 8 || box.width > 420 || box.height > 120) return false;
    const top = root.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
    return !!top && (e.contains(top) || top.contains(e)) && !!findWindow(e);
  };
  const words = new RegExp(`^(?:${wordsPattern})[.!]*$`, 'iu');
  const marks = new RegExp(marksPattern, 'iu');
  const parts = 'button, [role=button], a, input[type=button], [class*=close i], [aria-label], '
    + '[title]';
  const buttons = roots.flatMap(root => [...root.querySelectorAll(parts)].map(e => [e, root]));
  const readText = e => (e.innerText || e.value || '').trim().replace(/\\s+/g, ' ');
  const readMarks = e => ['aria-label', 'title', 'id', 'class', 'data-testid']
    .map(name => e.getAttribute(name)).join(' ');
  for (const [e, root] of buttons) if (words.test(readText(e)) && isOnTop(e, root)) return e;
  for (const [e, root] of buttons) {
    if (readText(e).length < 3 && marks.test(readMarks(e)) && isOnTop(e, root)) return e;
  }
  // 'Get 10% off' of many shops lies in a frame of another site.
  const ads = /google_ads|doubleclick|googlesyndication|adnxs|taboola|outbrain|advert|\\bads?\\b/i;
  const frame = covers.find(e => e.localName === 'iframe');
  if (isFrame || !frame) return null;
  return ads.test(`${frame.id} ${frame.name} ${frame.className} ${frame.src}`) ? null : frame;
}"""

YOUTUBE_URL = 'https://www.youtube.com/'
YOUTUBE_NAME = 'YouTube'
YOUTUBE_HOST = 'youtube.com'
YOUTUBE_ENTRY = 'input[name="search_query"]'
YOUTUBE_SUGGESTIONS = '[role="listbox"] [role="option"]'
# A new visitor gets no videos on the first page: 'Your YouTube history is off'.
YOUTUBE_RESULT = 'ytd-video-renderer a#video-title'
# '/watch?v=…&list=…' of YouTube is a list that goes on by itself, '/shorts/' has no end.
VIDEOS_JS = """selector => [...document.querySelectorAll(selector)].filter(link => {
  const address = new URL(link.href);
  const ads = 'ytd-ad-slot-renderer, ytd-promoted-video-renderer, ytd-in-feed-ad-layout-renderer';
  return address.pathname === '/watch' && !address.searchParams.has('list')
    && link.checkVisibility() && !link.closest(ads);
}).slice(0, 12)"""
# '12:34' or '1:02:03' on the picture of a video, a live one has none. The card says it twice.
VIDEO_FACTS_JS = """links => links.map(link => {
  const card = link.closest('ytd-video-renderer, yt-lockup-view-model, ytd-compact-video-renderer');
  const clock = [...(card || link).querySelectorAll(
    `badge-shape, .ytBadgeShapeText, .badge-shape-wiz__text,
      #text.ytd-thumbnail-overlay-time-status-renderer`,
  )].map(e => (e.textContent || '').trim().match(/^(?:\\d+:)?\\d{1,2}:\\d{2}/)).find(Boolean);
  const seconds = clock ? clock[0].split(':').reduce((sum, part) => sum * 60 + Number(part), 0) : 0;
  return [(link.title || link.innerText).trim().split('\\n')[0].slice(0, 200), seconds];
})"""
RELATED_VIDEO = (
    '#related a[href^="/watch"][class*="Title"], '
    '#related a.yt-simple-endpoint[href^="/watch"]:has(#video-title)'
)
PLAYER_JS = """() => {
  const player = document.querySelector('#movie_player');
  const video = player?.querySelector('video');
  if (!video) return null;
  return [
    video.currentTime,
    Number.isFinite(video.duration) ? video.duration : 0,
    video.paused,
    video.ended,
    player.classList.contains('ad-showing'),
    player.querySelector('.ytp-error')?.checkVisibility() ?? false,
  ];
}"""
SKIP_AD_BUTTON = '.ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern'
# 'YouTube Premium' with 'No thanks', 'Video paused. Continue watching?' with 'Yes'.
YOUTUBE_WINDOW_BUTTONS = (
    'yt-mealbar-promo-renderer #dismiss-button button, '
    'yt-confirm-dialog-renderer #confirm-button button'
)
PLAY_BUTTON = '.ytp-play-button'

CLOSED_BROWSER_TEXT = 'Its browser was closed'
CLOSED_TAB_TEXT = 'its tab was closed'
NOTHING_OPENS_TEXT = 'Nothing opens. {place}: {reason}'
NO_INPUT_TEXT = 'Turn the human input on before a warm-up: attach_humanize(context=…)'
CHALLENGE_TEXT = 'asks for a captcha'
BLOCKED_TEXT = 'does not let the browser in'
REFUSED_TEXT = 'does not let the browser in (HTTP {status})'
SILENT_TEXT = 'does not answer'
NO_ENGINE_TEXT = 'no search engine answers'
ENOUGH_SEARCHES_TEXT = 'this IP has searched enough for now'
NO_TIME_TEXT = 'no time left'
NO_FIELD_TEXT = 'shows no search field'
NO_RESULTS_TEXT = 'shows no results'
NO_VIDEO_TEXT = 'does not play videos'
