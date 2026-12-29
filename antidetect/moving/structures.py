from enum import StrEnum
from typing import NamedTuple, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ModelWrapValidatorHandler,
    PrivateAttr,
    SecretStr,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)

from antidetect.constants import EXTENSION_PAGE_URL
from antidetect.structures import FingerprintPlatform


class SourceKind(StrEnum):
    """
    Antidetect browser that profiles come from, the most used ones first.
    """
    DOLPHIN = 'dolphin'
    ADSPOWER = 'adspower'
    OCTO = 'octo'
    GOLOGIN = 'gologin'
    MULTILOGIN = 'multilogin'
    MORELOGIN = 'morelogin'
    VISION = 'vision'
    UNDETECTABLE = 'undetectable'


class SourceInfo(NamedTuple):
    """
    Name of another browser and the steps of a person before its profiles come here.
    """
    title: str
    need: str
    steps: tuple[str, ...]
    takes_token: bool = True
    needs_token: bool = True
    port: int | None = None
    note: str = ''
    is_beta: bool = False  # no real account has given its profiles yet


class SourceAccess(NamedTuple):
    """
    Token and port that a person has given, they live as long as the move.
    """
    token: SecretStr = SecretStr('')
    port: int | None = None


class SourceProxy(NamedTuple):
    """
    Proxy of another browser, 'problem' says why it cannot come, a pending one has no address yet.
    """
    scheme: str = ''
    host: str = ''
    port: str = ''
    username: str = ''
    password: str = ''
    rotate_url: str = ''
    problem: str = ''
    missing_field: str = ''
    is_pending: bool = False


class SourceExtension(NamedTuple):
    """
    Extension of a profile, a browser names it by its id in the Chrome Web Store or by its title.
    """
    extension_id: str = ''
    title: str = ''

    @property
    def url(self) -> str:
        """
        Return its page in the Chrome Web Store, '' for an extension without an id.
        """
        if not self.extension_id:
            return ''

        return EXTENSION_PAGE_URL.format(extension_id=self.extension_id)


class SourceProfile(NamedTuple):
    """
    Profile of another antidetect browser, 'cookie_problem' says why it gives no cookies.
    """
    source_id: str
    name: str
    folder: str = ''
    folder_id: str = ''
    tags: tuple[str, ...] = ()
    notes: str = ''
    proxy: SourceProxy | None = None
    pages: tuple[str, ...] = ()
    extensions: tuple[SourceExtension, ...] = ()
    platform: FingerprintPlatform | None = None
    is_phone: bool = False
    language: str = ''
    cookie_problem: str = ''


class SourceReply(NamedTuple):
    """
    Answer of a cloud or of an app on this computer, the content of one that is no JSON is None.
    """
    status: int
    content: JsonValue
    retry_after_s: float = 0.0
    is_app: bool = False


class SourceAnswer(BaseModel):
    """
    Part of an answer of another browser, a wrong value of an optional field is its default.
    """
    model_config = ConfigDict(
        coerce_numbers_to_str=True,
        populate_by_name=True,
    )
    _content: dict[str, JsonValue] = PrivateAttr(default_factory=dict)

    @property
    def content(self) -> dict[str, JsonValue]:
        """
        Return the answer as it came.
        """
        return self._content

    @model_validator(mode='wrap')
    @classmethod
    def keep_content(
        cls,
        content: JsonValue,
        handler: ModelWrapValidatorHandler[Self],
    ) -> Self:
        """
        Keep the answer, the model has only the fields that it knows.
        """
        answer: Self = handler(content)
        if isinstance(content, dict):
            answer._content = content

        return answer

    @field_validator('*', mode='wrap')
    @classmethod
    def take_default(
        cls,
        value: JsonValue,
        handler: ValidatorFunctionWrapHandler,
        info: ValidationInfo,
    ) -> object:
        """
        Return the default for a null or for a value of another type.
        """
        try:
            return handler(value)

        except ValidationError:
            if cls.model_fields[info.field_name].is_required():
                raise

            return cls.model_fields[info.field_name].get_default(
                call_default_factory=True,
            )


class NamedAnswer(SourceAnswer):
    """
    Folder or saved page: {"id": 7, "name": "Shops"}.
    """
    answer_id: str = Field(alias='id')
    name: str = ''
    url: str = ''


class DolphinProxy(SourceAnswer):
    """
    Proxy of Dolphin{anty}, a list has only true for its link.
    """
    kind: str = Field(default='', alias='type')
    host: str = ''
    port: str = ''
    login: str = ''
    password: str = ''
    rotate_url: str = Field(default='', alias='changeIpUrl')


class DolphinChoice(SourceAnswer):
    """
    Setting of Dolphin{anty}: {"mode": "manual", "value": "de_DE"}.
    """
    mode: str = ''
    value: str = ''


class DolphinExtension(SourceAnswer):
    """
    Extension of Dolphin{anty}, 'url' is its page in the Chrome Web Store.
    """
    url: str = ''


class DolphinProfile(SourceAnswer):
    """
    Profile of Dolphin{anty}.
    """
    profile_id: str = Field(alias='id')
    name: str = ''
    tags: list[str] = Field(default_factory=list)
    platform: str = ''
    proxy: DolphinProxy | None = None
    folder_id: str = Field(default='', alias='folder')
    pages: list[NamedAnswer] = Field(default_factory=list, alias='homepages')
    locale: DolphinChoice = Field(default_factory=DolphinChoice)
    notes: JsonValue = None
    extensions: list[DolphinExtension] = Field(default_factory=list)
    has_password: bool = Field(default=False, alias='requirePassword')
    is_local: bool = Field(default=False, alias='cloudSyncDisabled')


class AdsPowerProxy(SourceAnswer):
    """
    Proxy in a profile of AdsPower, 'proxy_soft' is 'other', 'no_proxy' or a seller.
    """
    proxy_soft: str = ''
    proxy_type: str = ''
    proxy_host: str = ''
    proxy_port: str = ''
    proxy_user: str = ''
    proxy_password: str = ''
    proxy_url: str = ''


class AdsPowerSavedProxy(SourceAnswer):
    """
    Proxy of the list of AdsPower that profiles have only the number of.
    """
    proxy_id: str
    kind: str = Field(default='', alias='type')
    host: str = ''
    port: str = ''
    user: str = ''
    password: str = ''
    proxy_url: str = ''


class AdsPowerProfile(SourceAnswer):
    """
    Profile of AdsPower.
    """
    profile_id: str
    name: str = ''
    number: str = Field(default='', alias='profile_no')
    group_name: str = ''
    remark: str = ''
    platform: str = ''
    proxy: AdsPowerProxy = Field(
        default_factory=AdsPowerProxy,
        alias='user_proxy_config',
    )
    saved_proxy_id: str = Field(default='', alias='fbcc_proxy_acc_id')


class GoLoginNavigator(SourceAnswer):
    """
    Part of the fingerprint of GoLogin with its language.
    """
    language: str = ''


class GoLoginProxy(SourceAnswer):
    """
    Proxy of GoLogin, 'mode' is a protocol, 'none' or a proxy that GoLogin sells.
    """
    mode: str = ''
    host: str = ''
    port: str = ''
    username: str = ''
    password: str = ''
    rotate_url: str = Field(default='', alias='changeIpUrl')


class GoLoginProfile(SourceAnswer):
    """
    Profile of GoLogin, a list has only the kind and the host of its proxy.
    """
    profile_id: str = Field(alias='id')
    name: str = ''
    notes: str = ''
    system: str = Field(default='', alias='os')
    folders: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    extensions: list[str] = Field(
        default_factory=list,
        alias='chromeExtensions',
    )
    navigator: GoLoginNavigator = Field(default_factory=GoLoginNavigator)
    has_own_language: bool = Field(default=True, alias='autoLang')
    start_url: str = Field(default='', alias='startUrl')
    proxy: GoLoginProxy = Field(default_factory=GoLoginProxy)
    proxy_kind: str = Field(default='', alias='proxyType')
    host: str = ''
    port: str = ''
    is_proxy_on: bool = Field(default=True, alias='proxyEnabled')


class MultiloginProxy(SourceAnswer):
    """
    Proxy of Multilogin, one of its own has a number in place of the host.
    """
    kind: str = Field(default='', alias='type')
    host: str = ''
    port: str = ''
    username: str = ''
    password: str = ''


class MultiloginLocalization(SourceAnswer):
    """
    Languages of a fingerprint of Multilogin.
    """
    locale: str = ''


class MultiloginFingerprint(SourceAnswer):
    """
    Own fingerprint of a profile of Multilogin, empty for an automatic one.
    """
    localization: MultiloginLocalization = Field(
        default_factory=MultiloginLocalization,
    )


class MultiloginFlags(SourceAnswer):
    """
    Which parts of a profile of Multilogin have own values: 'custom', 'mask', 'disabled'.
    """
    proxy_masking: str = ''
    localization_masking: str = ''


class MultiloginParameters(SourceAnswer):
    """
    Settings of a profile of Multilogin, it has only those that were given.
    """
    proxy: MultiloginProxy | None = None
    pages: list[str] = Field(default_factory=list, alias='custom_start_urls')
    flags: MultiloginFlags = Field(default_factory=MultiloginFlags)
    fingerprint: MultiloginFingerprint = Field(
        default_factory=MultiloginFingerprint,
    )


class MultiloginProfile(SourceAnswer):
    """
    Profile of Multilogin, the search has no parameters and the settings have no folder.
    """
    profile_id: str = Field(alias='id')
    name: str = ''
    notes: str = ''
    system: str = Field(default='', alias='os_type')
    folder_id: str = ''
    tags: list[str] = Field(default_factory=list)
    has_password: bool = Field(default=False, alias='password_protected')
    parameters: MultiloginParameters = Field(
        default_factory=MultiloginParameters,
    )


class MultiloginFolder(SourceAnswer):
    """
    Folder of Multilogin.
    """
    folder_id: str
    name: str = ''


class OctoProxy(SourceAnswer):
    """
    Proxy of Octo Browser.
    """
    kind: str = Field(default='', alias='type')
    host: str = ''
    port: str = ''
    login: str = ''
    password: str = ''
    rotate_url: str = Field(default='', alias='change_ip_url')


class OctoLanguages(SourceAnswer):
    """
    Languages of Octo Browser: {"type": "manual", "data": ["[ru-RU] Russian (Russia)"]}.
    """
    kind: str = Field(default='', alias='type')
    titles: list[str] = Field(default_factory=list, alias='data')


class OctoFingerprint(SourceAnswer):
    """
    Fingerprint of Octo Browser, only its system and languages.
    """
    system: str = Field(default='', alias='os')
    languages: OctoLanguages = Field(default_factory=OctoLanguages)


class OctoProfile(SourceAnswer):
    """
    Profile of Octo Browser, a list has no fingerprint and no extensions.
    """
    profile_id: str = Field(alias='uuid')
    name: str = Field(default='', alias='title')
    notes: str = Field(default='', alias='description')
    folder_id: str = Field(default='', alias='folder')
    tags: list[str] = Field(default_factory=list)
    pages: list[str] = Field(default_factory=list, alias='start_pages')
    proxy: OctoProxy | None = None
    has_password: bool = Field(default=False, alias='has_user_password')
    fingerprint: OctoFingerprint = Field(default_factory=OctoFingerprint)
    extensions: list[str] = Field(default_factory=list)


class OctoEntry(SourceAnswer):
    """
    Folder or extension of Octo Browser: {"uuid": "54d6…@2.0.12", "name": "Google Translate"}.
    """
    entry_id: str = Field(alias='uuid')
    name: str = ''


class OctoStart(SourceAnswer):
    """
    Running profile of Octo Browser.
    """
    profile_id: str = Field(default='', alias='uuid')
    debug_url: str = Field(default='', alias='ws_endpoint')


class MoreLoginProxy(SourceAnswer):
    """
    Proxy of MoreLogin, 'proxyType' is 0 http, 1 https, 2 socks5, 3 ssh.
    """
    kind: int = Field(default=-1, alias='proxyType')
    seller: int = Field(default=-1, alias='proxyProvider')
    host: str = Field(default='', alias='proxyIp')
    port: str = Field(default='', alias='proxyPort')
    username: str = ''
    password: str = ''
    rotate_url: str = Field(default='', alias='refreshUrl')


class MoreLoginTag(SourceAnswer):
    """
    Tag of MoreLogin.
    """
    name: str = Field(default='', alias='tagName')


class MoreLoginStart(SourceAnswer):
    """
    Pages that MoreLogin opens with a profile.
    """
    pages: list[str] = Field(default_factory=list, alias='autoOpenUrls')


class MoreLoginProfile(SourceAnswer):
    """
    Profile of MoreLogin, a list has no system, pages and cookies.
    """
    profile_id: str = Field(alias='id')
    name: str = Field(default='', alias='envName')
    group_name: str = Field(default='', alias='groupName')
    tags: list[MoreLoginTag] = Field(default_factory=list, alias='tagInfos')
    notes: str = Field(default='', alias='envRemark')
    proxy: MoreLoginProxy | None = None
    system: int = Field(default=0, alias='operatorSystemId')
    start: MoreLoginStart = Field(
        default_factory=MoreLoginStart,
        alias='afterStartupConfig',
    )
    cookies: JsonValue = None


class VisionFolder(SourceAnswer):
    """
    Folder of Vision.
    """
    folder_id: str = Field(alias='id')
    name: str = Field(default='', alias='folder_name')


class VisionProxy(SourceAnswer):
    """
    Proxy of Vision: {"proxy_type": "SOCKS5", "proxy_ip": "203.0.113.5", ...}.
    """
    proxy_id: str = Field(default='', alias='id')
    kind: str = Field(default='', alias='proxy_type')
    host: str = Field(default='', alias='proxy_ip')
    port: str = Field(default='', alias='proxy_port')
    username: str = Field(default='', alias='proxy_username')
    password: str = Field(default='', alias='proxy_password')
    rotate_url: str = Field(default='', alias='update_url')


class VisionProfile(SourceAnswer):
    """
    Profile of Vision.
    """
    profile_id: str = Field(alias='id')
    name: str = Field(default='', alias='profile_name')
    notes: str = Field(default='', alias='profile_notes')
    tags: list[JsonValue] = Field(default_factory=list, alias='profile_tags')
    platform: str = ''
    proxy_id: str = ''
    proxy: VisionProxy | None = None


class UndetectableProfile(SourceAnswer):
    """
    Profile of Undetectable, a list has no proxy, notes and system.
    """
    name: str = ''
    folder: str = ''
    tags: list[str] = Field(default_factory=list)
    notes: str = ''
    proxy: str = ''
    system: str = Field(default='', alias='os')


class UndetectableProxy(SourceAnswer):
    """
    Saved proxy of Undetectable.
    """
    kind: str = Field(default='', alias='type')
    host: str = ''
    port: str = ''
    login: str = ''
    password: str = ''
    rotate_url: str = Field(default='', alias='ipchangelink')
