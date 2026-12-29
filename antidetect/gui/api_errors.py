from collections.abc import Awaitable, Callable
from functools import partial
from urllib.parse import urlencode

from fastapi import Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import JsonValue, ValidationError
from starlette.requests import ClientDisconnect

from antidetect.geo import GeoLookupError
from antidetect.gui.api_constants import (
    ERROR_CODE_BY_EXIT_FAILURE,
    ERROR_CODE_BY_TYPE,
    ERROR_FACT_BY_CODE,
    JSON_BODY_TEXT,
    MISSING_PROFILE_HINT,
    MISSING_TRASH_HINT,
    TAKEN_NAME_HINT,
)
from antidetect.gui.api_structures import (
    ErrorBody,
    ErrorCode,
    ErrorFact,
    FieldProblem,
    InvalidRequestBody,
)
from antidetect.sticky import ExitUnavailableError
from antidetect.store import DuplicateNameError, ProfileNotFoundError
from antidetect.structures import ExitFailure
from antidetect.trash import NotInTrashError


class ApiError(Exception):
    """
    Refusal of the API with its stable code.
    """

    def __init__(self, code: ErrorCode, detail: str | list[FieldProblem]):
        super().__init__(detail)
        self.code: ErrorCode = code
        self.detail: str | list[FieldProblem] = detail

    @property
    def text(self) -> str:
        """
        Return the refusal in one line: 'query.headles: Unknown parameter. Known: headless, ...'.
        """
        if isinstance(self.detail, str):
            return self.detail

        return '; '.join(
            f'{".".join(map(str, problem.loc))}: {problem.msg}'
            for problem in self.detail
        )

    def generate_response(self) -> JSONResponse:
        """
        Generate the HTTP answer.
        """
        body: ErrorBody | InvalidRequestBody
        if isinstance(self.detail, str):
            body = ErrorBody(detail=self.detail, code=self.code)
        else:
            body = InvalidRequestBody(detail=self.detail, code=self.code)

        return JSONResponse(
            content=body.model_dump(mode='json'),
            status_code=ERROR_FACT_BY_CODE[self.code].status_code,
        )


API_ERRORS: tuple[type[Exception], ...] = (
    ApiError,
    RequestValidationError,
    ValidationError,
    *(error_type for error_type, _ in ERROR_CODE_BY_TYPE),
)


class ErrorTranslator:
    """
    Errors of the app as refusals of the API and as the error answers of its OpenAPI document.
    """

    @staticmethod
    def _describe_problem(
        problem: dict,
        section: str | None,
        known_names: list[str],
    ) -> FieldProblem:
        """
        Describe a wrong field without its value: {'type': 'missing', 'loc': ('body', 'name'), ...}.
        """
        loc: list[str | int] = list(problem['loc'])
        if section:
            loc = [section, *loc]
        text: str = problem['msg'].removeprefix('Value error, ')
        if problem['type'] == 'extra_forbidden' and len(loc) == 2:
            text = f'Unknown name. Known: {", ".join(known_names)}'
        elif problem['type'] == 'json_invalid':
            text = f'This is not JSON: {problem["ctx"]["error"]}'
        elif loc == ['body'] and problem['type'] == 'missing':
            text = JSON_BODY_TEXT
        elif problem['type'] == 'model_attributes_type':
            # A body without 'Content-Type: application/json' reaches the model as bytes.
            text = JSON_BODY_TEXT if loc == ['body'] else 'Input should be a JSON object'

        return FieldProblem(loc=loc, msg=text, type=problem['type'])

    @classmethod
    def translate_validation(
        cls,
        error: RequestValidationError | ValidationError,
        known_names: list[str],
        section: str | None = None,
    ) -> ApiError:
        """
        Translate wrong fields of a request, the names of its body or query are the known ones.
        """
        problems: list[FieldProblem] = [
            cls._describe_problem(
                problem=problem,
                section=section,
                known_names=known_names,
            )
            for problem in error.errors()
        ]

        return ApiError(code=ErrorCode.INVALID_REQUEST, detail=problems)

    @staticmethod
    def translate(error: Exception) -> ApiError:
        """
        Translate an error of the app into a refusal with its code.
        """
        if isinstance(error, ApiError):
            return error

        text: str = str(error) or type(error).__name__
        if isinstance(error, ProfileNotFoundError):
            text = f'{text}: {MISSING_PROFILE_HINT}'
        if isinstance(error, NotInTrashError):
            text = f'{text}: {MISSING_TRASH_HINT}'
        if isinstance(error, DuplicateNameError):
            text = f'{text}: {TAKEN_NAME_HINT}'
        if isinstance(error, ExitUnavailableError):
            return ApiError(
                code=ERROR_CODE_BY_EXIT_FAILURE[error.failure],
                detail=text,
            )

        if (
                isinstance(error, GeoLookupError)
                and error.failure is ExitFailure.NO_TUNNEL
        ):
            return ApiError(code=ErrorCode.TUNNEL_MISSING, detail=text)

        code: ErrorCode = next(
            code
            for error_type, code in ERROR_CODE_BY_TYPE
            if isinstance(error, error_type)
        )

        return ApiError(code=code, detail=text)

    @staticmethod
    def generate_responses(*codes: ErrorCode) -> dict[int | str, dict]:
        """
        Generate the error answers of an operation, codes with one status share an answer.
        """
        responses: dict[int | str, dict] = {}
        for code in codes:
            fact: ErrorFact = ERROR_FACT_BY_CODE[code]
            body: ErrorBody | InvalidRequestBody = ErrorBody(
                detail=fact.example,
                code=code,
            )
            if code is ErrorCode.INVALID_REQUEST:
                problem: FieldProblem = FieldProblem(
                    loc=['body', 'timezone'],
                    msg=fact.example,
                    type='value_error',
                )
                body = InvalidRequestBody(detail=[problem], code=code)
            response: dict = responses.setdefault(
                fact.status_code,
                {
                    'model': type(body),
                    'description': '',
                    'content': {'application/json': {'examples': {}}},
                },
            )
            line: str = f'`{code.value}`: {fact.meaning}'
            response['description'] = f'{response["description"]}\n\n{line}'.strip()
            response['content']['application/json']['examples'][code.value] = {
                'summary': fact.meaning,
                'value': body.model_dump(mode='json'),
            }

        return responses


class ApiRoute(APIRoute):
    """
    Route that answers an error with its text and code and refuses unknown parameters.
    """

    @property
    def parameter_names(self) -> set[str]:
        """
        Return the names of the parameters that the address of the route takes.
        """
        return {parameter.alias for parameter in self.dependant.query_params}

    def _list_body_names(self) -> list[str]:
        """
        List the fields that the body of the route takes.
        """
        if not self.body_field:
            return []

        return sorted(self.body_field.field_info.annotation.model_fields)

    async def _take_body_parameters(self, request: Request):
        """
        Take the parameters that a script sends in the body: '{"headless": true}' of a start.
        """
        try:
            body: JsonValue = await request.json()

        except (RecursionError, ValueError):
            return

        if not isinstance(body, dict):
            return

        value_by_name: dict[str, str] = {
            name: str(value)
            for name, value in body.items()
            if name in self.parameter_names and value is not None
        }
        # FastAPI takes the last value of a repeated name, 'limit=10&limit=5' -> 5: the address goes
        # after the body.
        parts: list[bytes] = [
            urlencode(value_by_name).encode(),
            request.scope['query_string'],
        ]
        request.scope['query_string'] = b'&'.join(filter(None, parts))

    def _check_query(self, request: Request):
        """
        Refuse a parameter that the route does not have: '?tags=shop' in place of '?tag=shop'.
        """
        problems: list[FieldProblem] = [
            FieldProblem(
                loc=['query', name],
                msg=f'Unknown name. Known: {", ".join(sorted(self.parameter_names)) or "none"}',
                type='extra_forbidden',
            )
            for name in request.query_params
            if name not in self.parameter_names and name != 'token'
        ]
        if problems:
            raise ApiError(code=ErrorCode.INVALID_REQUEST, detail=problems)

    async def _serve(
        self,
        handler: Callable[[Request], Awaitable[Response]],
        request: Request,
    ) -> Response:
        """
        Run a handler and answer its errors.
        """
        try:
            # 'curl -T places.sqlite' sends hundreds of megabytes to a route that takes a file.
            if not self.body_field and not self.openapi_extra:
                await self._take_body_parameters(request)
            self._check_query(request)
            return await handler(request)

        except RequestValidationError as error:
            refusal: ApiError = ErrorTranslator.translate_validation(
                error=error,
                known_names=self._list_body_names(),
            )

        except API_ERRORS as error:
            refusal = ErrorTranslator.translate(error)

        except ClientDisconnect:
            # 'curl -T places.sqlite' was stopped in the middle: nobody reads the answer.
            return Response(status_code=status.HTTP_400_BAD_REQUEST)

        return refusal.generate_response()

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        """
        Return the handler that FastAPI calls for a request.
        """
        return partial(self._serve, super().get_route_handler())
