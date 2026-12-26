import asyncio
from collections.abc import Callable
from types import SimpleNamespace

from antidetect.humanize import PAGE_ATTRIBUTE


class FakeTab:
    """Вкладка браузера: помнит, кто её открыл, и зовёт обработчики событий."""

    def __init__(self, url: str = 'about:blank', opener: 'FakeTab | None' = None):
        self.url = url
        self.handlers: dict[str, list[Callable]] = {}
        self.has_closed = False
        self.shown_count = 0
        self._impl_obj = SimpleNamespace(_opener=opener._impl_obj if opener else None)
        # Знак живого ввода: без него прогрев не начинается.
        setattr(self, PAGE_ATTRIBUTE, True)

    def on(self, name: str, handler: Callable):
        """Запоминает обработчик."""
        self.handlers.setdefault(name, []).append(handler)

    def remove_listener(self, name: str, handler: Callable):
        """Забывает обработчик."""
        self.handlers[name].remove(handler)

    def send(self, name: str, event: object):
        """Рассылает событие."""
        for handler in list(self.handlers.get(name, [])):
            handler(event)

    def is_closed(self) -> bool:
        """Закрыта ли вкладка."""
        return self.has_closed

    async def close(self):
        """Закрывает вкладку."""
        self.has_closed = True

    async def bring_to_front(self):
        """Считает показы."""
        self.shown_count += 1


class FakeBrowser(FakeTab):
    """Браузер с одной пустой вкладкой."""

    def __init__(self):
        super().__init__()
        self.pages = [FakeTab()]

    def open_tab(self, tab: FakeTab) -> FakeTab:
        """Открывает вкладку, о которой узнают слушатели."""
        self.pages.append(tab)
        self.send('page', tab)

        return tab

    async def new_page(self) -> FakeTab:
        """Открывает пустую вкладку, как Ctrl+T."""
        await asyncio.sleep(0)

        return self.open_tab(FakeTab())
