# tilda-mcp-cloud

Клиент Tilda MCP для Codex Cloud. Требуется Python 3.11 или новее.

В настройках облачной среды разрешите домен `tilda.ru` и привяжите к нему HTTP-секрет `TILDA_MCP_TOKEN`. Клиент подключается к `https://tilda.ru/api/mcp/` через штатный HTTPS-прокси, отправляет Bearer-авторизацию и использует идентификатор MCP-сессии, если сервер его возвращает.

Установите зависимости из виртуального окружения или в настройке запуска облачной среды.

```sh
python -m pip install -r requirements.txt
```

```sh
python tilda_mcp.py tools
python tilda_mcp.py schema get_pages
python tilda_mcp.py call get_projects
python tilda_mcp.py call get_pages '{"projectid":123456}'
python tilda_mcp.py call get_page_records '{"pageid":123456}'
```

Подставьте идентификаторы из предыдущих ответов. Команда `schema` выводит описание и схемы инструмента, а `call` принимает JSON-объект с его аргументами. Вывод `call` может содержать данные сайта.

Для серии вызовов в одной сессии используйте клиент напрямую.

```python
from tilda_mcp import TildaClient

async with TildaClient.connect() as client:
    tools = await client.list_tools()
    pages = await client.call_tool("get_pages", {"projectid": project_id})
```

По умолчанию доступны только операции из `READ_ONLY_TOOLS`. Для изменения или публикации флаг `--allow-write` (в Python `allow_write=True`) разрешается использовать по прямому поручению пользователя и при наличии прав ключа. Сервер проверяет права на каждый вызов.

При HTTP 401 проверьте привязку и срок действия ключа, при HTTP 403 проверьте права ключа и сетевую политику. Истёкший ключ обновите в настройках Codex Cloud.
