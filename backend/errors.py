"""Stable, safe messages for the panel API. Never serialize validation inputs."""
from fastapi.responses import JSONResponse

FIELDS = {
    "username": "Логин", "display_name": "Имя пользователя", "password": "Пароль",
    "role": "Роль", "active": "Активность", "user_id": "Пользователь",
    "rule_id": "Правило", "scope_prefix": "Префикс пути", "pattern": "Выражение",
    "effect": "Действие правила", "permissions": "Права",
    "permissions.create": "Создание", "permissions.replace": "Замена",
    "permissions.mkdir": "Создание папки", "permissions.delete": "Удаление",
    "permissions.rename": "Перемещение", "operation": "Операция",
    "path": "Путь", "target_path": "Путь назначения", "limit": "Лимит",
    "before_id": "Позиция журнала", "include_tests": "Тестовые события", "body": "Запрос",
}

MESSAGES = {
    "Invalid credentials": "Неверный логин или пароль.",
    "Authentication required": "Сессия истекла. Войдите снова.",
    "Invalid CSRF token": "Сессия изменилась. Обновите страницу и повторите действие.",
    "Administrator required": "Для этого действия нужны права администратора.",
    "Too many login attempts": "Слишком много попыток входа. Повторите через 5 минут.",
    "Authentication service busy": "Сервис авторизации занят. Повторите попытку.",
    "User not found": "Пользователь не найден. Обновите список.",
    "Rule not found": "Правило не найдено. Обновите список.",
    "Username already exists": "Пользователь с таким логином уже существует.",
    "Username reserved for the primary administrator": "Этот логин зарезервирован для главного администратора.",
    "Primary administrator is managed through FTP_USER and FTP_PASSWORD": "Главная учётная запись управляется через FTP_USER и FTP_PASSWORD.",
    "Primary administrator password is managed through FTP_PASSWORD": "Пароль главного администратора меняется через FTP_PASSWORD.",
    "Primary administrator has unrestricted FTP access": "Главный администратор имеет полный доступ по FTP.",
    "At least one active administrator must remain": "Должен остаться хотя бы один активный администратор.",
    "Cannot delete own account": "Нельзя удалить собственную учётную запись.",
    "Only FTP users may have FTP rules": "Правила FTP можно назначать только FTP-пользователям.",
    "Remove FTP rules before changing role": "Перед сменой роли удалите правила доступа FTP.",
    "Database busy": "База данных занята. Повторите действие.",
    "Database unavailable": "База данных временно недоступна.",
    "No changes": "Нет изменений для сохранения.",
    "Invalid path": "Недопустимый путь. Укажите путь внутри каталога публикаций.",
    "Directory not found": "Папка не найдена или недоступна.",
    "Directory too large": "В папке слишком много файлов для отображения.",
    "Catalog unavailable": "Каталог публикаций пока недоступен. Повторите обновление.",
    "Origin forbidden": "Запрос пришёл с недопустимого адреса.",
    "Cross-site request forbidden": "Запрос с другого сайта запрещён.",
    "Invalid content length": "Некорректный размер запроса.",
    "Request too large": "Запрос слишком большой.",
    "Not Found": "Запрошенный адрес не найден.",
    "Method Not Allowed": "Эта операция не поддерживается.",
}

def response_error(status, detail, fields=None, headers=None):
    content = {"detail": MESSAGES.get(detail, detail)}
    if fields:
        content["errors"] = fields
    return JSONResponse(status_code=status, content=content, headers={
        **(headers or {}), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    })


def validation_response(exc):
    fields = []
    messages = []
    for item in exc.errors()[:20]:
        raw_type = item.get("type", "")
        raw_loc = item.get("loc", ())
        field = ".".join(str(p) for p in raw_loc[1:])
        if field not in FIELDS or raw_type == "extra_forbidden":
            field = "body"
        if raw_type == "extra_forbidden":
            code, message = "unknown_field", "Запрос содержит неподдерживаемые поля."
        elif raw_type in {"json_invalid", "model_attributes_type", "model_type", "dict_type"}:
            code, message = "invalid_format", "Проверьте формат запроса."
        elif raw_type == "missing":
            code, message = "required", f"{FIELDS[field]}: обязательное поле."
        elif raw_type in {"string_too_short", "too_short"}:
            code = "too_short"
            if field == "password":
                message = "Пароль должен содержать не менее 16 символов." if item.get("ctx", {}).get("min_length") == 16 else "Введите пароль."
            else:
                message = f"{FIELDS[field]}: слишком короткое значение."
        elif raw_type in {"string_too_long", "too_long"}:
            code, message = "too_long", f"{FIELDS[field]}: слишком длинное значение."
        elif raw_type == "string_pattern_mismatch" and field == "username":
            code, message = "invalid_format", "Логин: от 3 до 64 символов, латинские буквы и цифры, дефис или подчёркивание."
        elif raw_type == "value_error" and field == "display_name":
            code, message = "invalid_value", "Введите имя пользователя без управляющих символов."
        elif raw_type == "value_error" and field == "password":
            code, message = "invalid_value", "Пароль не может состоять только из пробелов или содержать управляющие символы."
        elif raw_type.endswith("_type") or raw_type.endswith("_parsing"):
            code, message = "invalid_type", f"{FIELDS[field]}: неверный тип значения."
        else:
            code, message = "invalid_value", f"{FIELDS[field]}: недопустимое значение."
        entry = {"field": field, "code": code}
        if entry not in fields:
            fields.append(entry)
            messages.append(message)
    return response_error(422, " ".join(dict.fromkeys(messages)) or "Проверьте заполнение полей.", fields)


def policy_response(exc):
    message = str(exc)
    if message == "Invalid path":
        return response_error(422, "Укажите допустимый префикс пути.", [{"field": "scope_prefix", "code": "invalid_format"}])
    if message in {"Scope does not match pattern", "Scope must stop before a wildcard"}:
        return response_error(422, "Префикс должен соответствовать выражению и заканчиваться до первой маски.", [{"field": "scope_prefix", "code": "invalid_value"}])
    if message == "Expected all five boolean permissions":
        return response_error(422, "Укажите все пять разрешений.", [{"field": "permissions", "code": "invalid_value"}])
    if message == "Invalid effect":
        return response_error(422, "Выберите разрешение или запрет.", [{"field": "effect", "code": "invalid_value"}])
    return response_error(422, "Недопустимое выражение. Используйте шаблон года, серии и соревнования, например ^/2026/GNP/[^/]+/.*$.", [{"field": "pattern", "code": "invalid_format"}])


class PolicyValidationError(Exception):
    """A rule failed the restricted ACL grammar."""

