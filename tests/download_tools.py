"""Подставной браузер, который рассказывает о файлах сайтов, как настоящий."""
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

from patchright.async_api import Error as PlaywrightError


def make_tab(tab_id: str, *frames: dict | None) -> SimpleNamespace:
    """
    Вкладка со своим номером. У фрейма другого сайта есть своё дерево, фрейм того же сайта (None)
    виден только в дереве вкладки.
    """
    tree = {'frame': {'id': tab_id}, 'childFrames': [{'frame': {'id': f'{tab_id}-inner'}}]}
    tab = SimpleNamespace(tab_id=tab_id, tree=tree, is_gone=False)
    tab.frames = [tab, *(SimpleNamespace(tab_id=None, tree=frame, is_gone=frame is None) for frame in frames)]

    return tab


class FakePlace:
    """Разговор с одной вкладкой или с фреймом."""

    def __init__(self, place: SimpleNamespace):
        self.place = place

    async def send(self, method: str) -> dict:
        """Называет номер вкладки или её дерево фреймов."""
        if method == 'Target.getTargetInfo':
            return {'targetInfo': {'targetId': self.place.tab_id}}

        return {'frameTree': self.place.tree}

    async def detach(self):
        """Заканчивает разговор."""


class FileBrowser:
    """Браузер, которым управляет тест: помнит команды и кладёт файлы сайтов в «Загрузки»."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.browser = self
        self.commands: list[tuple[str, dict]] = []
        self.handlers: dict[str, Callable[[dict], None]] = {}
        self.is_quick = False

    async def new_browser_cdp_session(self) -> 'FileBrowser':
        """Сам себе сеанс."""
        return self

    async def new_cdp_session(self, place: SimpleNamespace) -> FakePlace:
        """Открывает разговор, у закрытой вкладки и у фрейма того же сайта его нет."""
        if place.is_gone:
            raise PlaywrightError('This frame does not have a separate CDP session')

        return FakePlace(place)

    def on(self, name: str, handler: Callable[[dict], None]):
        """Запоминает, кто слушает."""
        self.handlers[name] = handler

    def tell(self, guid: str, state: str = 'inProgress', received: int = 0, total: int = 0, **fields: str):
        """Сообщает, что с файлом."""
        self.handlers['Browser.downloadProgress'](
            {'guid': guid, 'state': state, 'receivedBytes': received, 'totalBytes': total} | fields,
        )

    async def send(self, method: str, parameters: dict | None = None) -> dict:
        """Записывает команду. Маленький файл успевает скачаться раньше, чем его остановят."""
        self.commands.append((method, parameters or {}))
        if method == 'Browser.cancelDownload' and not self.is_quick:
            self.tell(parameters['guid'], state='canceled')

        return {'browserContextId': 'spare'} if method == 'Target.createBrowserContext' else {}

    def list_methods(self) -> list[str]:
        """Имена команд по порядку."""
        return [method for method, _ in self.commands]

    def open_target(self, target_id: str, **parents: str):
        """Сообщает о новой вкладке или фрейме."""
        self.handlers['Target.targetCreated']({'targetInfo': {'targetId': target_id, 'type': 'page'} | parents})

    def begin(self, name: str, frame_id: str = 'own') -> str:
        """Сайт начал отдавать файл, возвращает номер загрузки."""
        guid = f'{name}-{len(self.commands)}'
        self.handlers['Browser.downloadWillBegin']({'guid': guid, 'frameId': frame_id, 'suggestedFilename': name})

        return guid

    def finish(self, guid: str, text: str = 'a,b\n1,2\n', size: int | None = None) -> Path:
        """Файл целиком лежит в «Загрузках». size: сколько байт отдал сайт, если на диске не столько."""
        self.folder.mkdir(exist_ok=True)
        path = self.folder / guid
        path.write_text(text, encoding='utf-8')
        received = len(text.encode()) if size is None else size
        self.tell(guid, state='completed', received=received, total=received, filePath=str(path))

        return path

    def give(self, name: str, frame_id: str = 'own') -> Path:
        """Сайт отдал файл сразу."""
        return self.finish(self.begin(name, frame_id=frame_id), text=name)
