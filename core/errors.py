"""Исключения проекта."""


class ExamError(Exception):
    """Базовая ошибка."""


class ConfigError(ExamError):
    """Ошибка конфигурации."""


class StepError(ExamError):
    """Шаг завершился неудачей."""


class WizardAbort(ExamError):
    """Пользователь прервал мастер."""