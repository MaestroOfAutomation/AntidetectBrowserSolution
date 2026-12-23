from pathlib import Path

from fastapi import FastAPI
from starlette.responses import FileResponse, PlainTextResponse, Response

from antidetect.ai.service import AiService
from antidetect.ai.structures import AiRun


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
        is_picture: bool = bool(run) and any(
            entry.picture == name
            for entry in run.entries
        )
        if not is_picture:
            return PlainTextResponse('No such screenshot', status_code=404)

        path: Path = self.service.get_run_folder(run) / name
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
