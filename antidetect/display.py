import asyncio
import shutil
import subprocess
import sys
from pathlib import Path
from time import monotonic

from loguru import logger


class VirtualDisplayError(RuntimeError):
    """
    Xvfb is missing or did not start.
    """


class VirtualDisplay:
    """
    Xvfb screen for a browser window on a Linux machine without a display.
    """

    def __init__(self):
        self.process: subprocess.Popen | None = None
        self.name: str | None = None
        self.start_timeout_s: float = 10.0

    @staticmethod
    def is_free(number: int) -> bool:
        """
        Check if no X server holds the display number.
        """
        lock_path: Path = Path(f'/tmp/.X{number}-lock')
        socket_path: Path = Path(f'/tmp/.X11-unix/X{number}')

        return not lock_path.exists() and not socket_path.exists()

    def stop(self):
        """
        Stop Xvfb.
        """
        if not self.process:
            return

        self.process.terminate()
        try:
            self.process.wait(timeout=5)

        except subprocess.TimeoutExpired:
            self.process.kill()
        self.process = None

    async def start(self) -> str:
        """
        Start Xvfb on a free display number and return its name: ':100'.
        """
        executable: str | None = shutil.which('Xvfb')
        if sys.platform != 'linux' or not executable:
            raise VirtualDisplayError(
                'headless="virtual" needs Linux with Xvfb (apt install xvfb), '
                'use headless=True elsewhere',
            )

        number: int = next(
            number
            for number in range(100, 200)
            if self.is_free(number)
        )
        self.process = subprocess.Popen(
            [executable, f':{number}', '-screen', '0', '1920x1080x24', '-nolisten', 'tcp'],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        socket_path: Path = Path(f'/tmp/.X11-unix/X{number}')
        started_at: float = monotonic()
        while not socket_path.exists():
            is_late: bool = monotonic() - started_at > self.start_timeout_s
            if self.process.poll() is not None or is_late:
                self.stop()
                raise VirtualDisplayError(f'Xvfb did not start on :{number}')

            await asyncio.sleep(0.05)

        self.name = f':{number}'
        logger.info('Virtual display started', display=self.name)

        return self.name
