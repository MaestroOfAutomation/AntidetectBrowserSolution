import asyncio
import json
import sys
from threading import Thread

from pydantic import JsonValue

from antidetect.agents.constants import PARSE_ERROR
from antidetect.agents.protocol import McpError, McpServer, Message


class StdioTransport:
    """
    MCP over the standard input and output of a process that an agent starts, a message in a line.
    """

    def __init__(self, server: McpServer):
        self.server: McpServer = server
        self.lines: asyncio.Queue[bytes] = asyncio.Queue()
        self.task_by_id: dict[JsonValue, asyncio.Task[None]] = {}
        # Windows refuses a connection to a closed port of 127.0.0.1 only after 2 seconds.
        self.end_pause_s: float = 5.0

    def _write(self, message: Message):
        """
        Write a message.
        """
        # Windows would write '\r\n' and cp1252 through 'sys.stdout'.
        sys.stdout.buffer.write(json.dumps(message).encode() + b'\n')
        sys.stdout.buffer.flush()

    async def _answer(self, message: Message):
        """
        Answer one request, others go on meanwhile.
        """
        try:
            answer, _ = await self.server.answer(
                message=message,
                notify=self._write,
            )

        finally:
            self.task_by_id.pop(message['id'], None)
        self._write(answer)

    def _receive(self, raw_message: JsonValue):
        """
        Start a request or stop one that the agent has cancelled.
        """
        try:
            message: Message = self.server.parse_message(raw_message)

        except McpError as error:
            self._write(error.generate_answer(None))
            return

        if self.server.is_request(message):
            self.task_by_id[message['id']] = asyncio.create_task(
                self._answer(message),
            )
            return

        task: asyncio.Task[None] | None = self.task_by_id.get(
            self.server.find_cancelled_id(message),
        )
        if task:
            task.cancel()

    def _read_lines(self, loop: asyncio.AbstractEventLoop):
        """
        Hand the lines of the input over to the loop, an empty one is its end.
        """
        line: bytes = b' '
        while line:
            line = sys.stdin.buffer.readline()
            loop.call_soon_threadsafe(self.lines.put_nowait, line)

    async def run(self):
        """
        Serve the agent until it closes the input.
        """
        # Workaround: asyncio reads no pipe of the standard input on Windows.
        reader: Thread = Thread(
            target=self._read_lines,
            args=(asyncio.get_running_loop(),),
            daemon=True,
        )
        reader.start()
        while line := await self.lines.get():
            if not line.strip():
                continue

            try:
                self._receive(json.loads(line))

            except (RecursionError, ValueError) as error:
                refusal: McpError = McpError(
                    code=PARSE_ERROR,
                    text=f'This is not JSON: {error}',
                )
                self._write(refusal.generate_answer(None))
        tasks: list[asyncio.Task[None]] = list(self.task_by_id.values())
        if tasks:
            await asyncio.wait(tasks, timeout=self.end_pause_s)
