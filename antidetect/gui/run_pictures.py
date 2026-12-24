from pathlib import Path

from fastapi import FastAPI
from starlette.responses import FileResponse, PlainTextResponse, Response

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun, RunEntry


class RunPictures:
    """
    Screenshots of the runs, each has an address in the app.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service

    @staticmethod
    def generate_url(run: AiRun, name: str) -> str:
        """
        Generate the address of a screenshot: '/run-pictures/1f3c9a7e/004.jpg'.
        """
        return f'/run-pictures/{run.run_id}/{name}'

    @staticmethod
    def find_last(run: AiRun) -> str | None:
        """
        Return the name of the last screenshot of a run.
        """
        for entry in reversed(run.entries):
            if entry.picture:
                return entry.picture

        return None

    async def serve(self, run_id: str, name: str) -> Response:
        """
        Return a screenshot, no other file of the run has an address.
        """
        run: AiRun | None = self.service.run_by_id.get(run_id)
        entries: list[RunEntry] = run.entries if run else []
        # A step draws its screenshot again after each action: '004.jpg' -> '004.1.jpg'.
        number: str = name.partition('.')[0]
        picture: str | None = next(
            (
                picture
                for entry in entries
                for picture in (entry.picture, entry.close_up)
                if picture and picture.partition('.')[0] == number
            ),
            None,
        )
        if not picture:
            return PlainTextResponse('No such screenshot', status_code=404)

        path: Path = self.service.get_run_folder(run) / picture
        if not path.is_file():
            return PlainTextResponse('No such screenshot', status_code=404)

        return FileResponse(path, headers={'Cache-Control': 'private, max-age=3600'})

    def register(self, app: FastAPI):
        """
        Add the address of the screenshots to the app.
        """
        # Workaround: ui.image(path) takes the route of its file away with the element, and a
        # second tab loses the same screenshot.
        app.add_api_route(
            '/run-pictures/{run_id}/{name}',
            self.serve,
            methods=['GET'],
            include_in_schema=False,
        )
