"""Tilda Streamable HTTP client and command-line interface."""

import argparse
import asyncio
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from urllib.request import getproxies, proxy_bypass

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError
from pydantic import ValidationError


URL = "https://tilda.ru/api/mcp/"
TIMEOUT = 30
READ_ONLY_TOOLS = frozenset({
    "get_projects",
    "get_pages",
    "get_page_records",
    "get_record_html",
    "get_zero_block",
})


class TildaError(Exception):
    """An error safe to show without exposing request or response data."""


class TildaAuthError(TildaError):
    """The credential is missing, rejected, expired, or lacks permissions."""


class TildaProtocolError(TildaError):
    """The HTTP transport or MCP exchange failed."""


def auth_error(status, message):
    message = message.lower()
    if "expired" in message or "истёк" in message or "истек" in message:
        return TildaAuthError("Срок действия ключа истёк. Обновите TILDA_MCP_TOKEN в Codex Cloud.")
    if status == 401 or any(marker in message for marker in ("invalid_token", "unauthorized")):
        return TildaAuthError("Ключ отклонён (401 или ошибка авторизации). Проверьте HTTP-секрет TILDA_MCP_TOKEN.")
    if status == 403 or any(marker in message for marker in ("forbidden", "insufficient_scope")):
        return TildaAuthError("Доступ запрещён (403 или ошибка прав). Проверьте права ключа и сетевую политику.")
    return None


class TildaClient:
    """Use one connection for sequential tool discovery and calls."""

    def __init__(self, session: ClientSession):
        self._session = session
        self._tools: dict[str, types.Tool] | None = None
        self._http_error: TildaError | None = None
        self._initialized = asyncio.Event()

    @classmethod
    @asynccontextmanager
    async def connect(cls):
        token = os.environ.get("TILDA_MCP_TOKEN")
        if not token:
            raise TildaAuthError("В среде отсутствует TILDA_MCP_TOKEN.")
        if not getproxies().get("https") or proxy_bypass("tilda.ru"):
            raise TildaProtocolError("Для tilda.ru требуется штатный HTTPS-прокси Codex Cloud.")

        async def observe(response):
            request = response.request
            if request.method != "POST":
                return
            method = json.loads(request.content)["method"]
            status = response.status_code
            if status in (401, 403):
                body = (await response.aread()).decode(errors="replace")
                client._http_error = auth_error(status, body + " " + response.headers.get("WWW-Authenticate", ""))
            elif status >= 300:
                client._http_error = TildaProtocolError(f"{method}: HTTP {status}.")
            if method == "notifications/initialized":
                if status != 202 and client._http_error is None:
                    client._http_error = TildaProtocolError(f"{method}: ожидался HTTP 202, получен {status}.")
                client._initialized.set()

        try:
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {token}"},
                timeout=TIMEOUT,
                trust_env=True,
                follow_redirects=False,
                event_hooks={"response": [observe]},
            ) as http:
                async with streamable_http_client(
                    URL, http_client=http, terminate_on_close=False,
                ) as (reader, writer, _):
                    async with ClientSession(
                        reader, writer, read_timeout_seconds=timedelta(seconds=TIMEOUT),
                    ) as session:
                        client = cls(session)
                        await client._request(session.initialize)
                        await client._request(
                            lambda: asyncio.wait_for(client._initialized.wait(), TIMEOUT),
                        )
                        yield client
        except BaseExceptionGroup as group:
            # AnyIO can wrap errors from inside the session in nested groups.
            error = group
            while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
                error = error.exceptions[0]
            if isinstance(error, TildaError):
                raise error from None
            raise

    async def _request(self, operation):
        try:
            result = await operation()
        except McpError as error:
            failure = self._http_error or auth_error(error.error.code, error.error.message)
            if failure is None:
                failure = TildaProtocolError(f"Ошибка MCP (код {error.error.code}).")
            raise failure from None
        except (httpx.HTTPError, ValidationError, RuntimeError, TimeoutError) as error:
            raise (self._http_error or TildaProtocolError(f"Сбой обмена MCP ({type(error).__name__}).")) from None
        if self._http_error is not None:
            raise self._http_error
        return result

    async def list_tools(self) -> dict[str, types.Tool]:
        if self._tools is None:
            tools = {}
            cursor = None
            while True:
                result = await self._request(lambda: self._session.list_tools(cursor=cursor))
                tools.update((tool.name, tool) for tool in result.tools)
                cursor = result.nextCursor
                if cursor is None:
                    break
            self._tools = tools
        return dict(self._tools)

    async def call_tool(
        self, name: str, arguments: dict, *, allow_write: bool = False,
    ) -> types.CallToolResult:
        if name not in READ_ONLY_TOOLS and not allow_write:
            raise TildaError("Инструмент закрыт по умолчанию. Для вызова нужно прямое поручение пользователя.")
        if not isinstance(arguments, dict):
            raise TildaError("Аргументы инструмента должны быть JSON-объектом.")
        if name not in await self.list_tools():
            raise TildaError("Сервер не объявил запрошенный инструмент.")
        result = await self._request(lambda: self._session.call_tool(name, arguments))
        if result.isError:
            message = " ".join(item.text for item in result.content if isinstance(item, types.TextContent))
            failure = auth_error(None, message)
            raise (failure or TildaError("Tilda вернула ошибку инструмента. Проверьте схему и значения аргументов."))
        return result


async def run(args):
    async with TildaClient.connect() as client:
        if args.command == "call":
            result = await client.call_tool(args.name, args.arguments, allow_write=args.allow_write)
            return result.model_dump(mode="json", by_alias=True, exclude_none=True)
        tools = await client.list_tools()
        if args.command == "tools":
            return [{"name": name, "allowed_by_default": name in READ_ONLY_TOOLS} for name in sorted(tools)]
        if args.name not in tools:
            raise TildaError("Сервер не объявил запрошенный инструмент.")
        return tools[args.name].model_dump(mode="json", by_alias=True, exclude_none=True)


def main():
    parser = argparse.ArgumentParser(description="Tilda MCP через штатный HTTPS-прокси Codex Cloud")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tools", help="Список инструментов")
    schema = commands.add_parser("schema", help="Схема инструмента")
    schema.add_argument("name")
    call = commands.add_parser("call", help="Вызов инструмента")
    call.add_argument("name")
    call.add_argument("arguments", nargs="?", default="{}", metavar="JSON")
    call.add_argument("--allow-write", action="store_true", help="Вызов вне списка операций чтения")
    args = parser.parse_args()
    if args.command == "call":
        if args.name not in READ_ONLY_TOOLS and not args.allow_write:
            parser.error("Инструмент закрыт по умолчанию. Для вызова нужно прямое поручение пользователя.")
        try:
            args.arguments = json.loads(args.arguments)
        except ValueError:
            parser.error("Некорректный JSON.")
        if not isinstance(args.arguments, dict):
            parser.error("Аргументы инструмента должны быть JSON-объектом.")

    # SDK debug logs may contain arguments and tool results.
    logging.disable(logging.CRITICAL)
    try:
        result = asyncio.run(run(args))
    except TildaError as error:
        print(f"Ошибка Tilda MCP: {error}", file=sys.stderr)
        raise SystemExit(1) from None
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
