"""Keep API results attached to the phase that started each request."""
import re
from urllib.parse import urlsplit


SAFE_MEDIA_DETAILS = {
    'Неверная ссылка на медиа', 'Неверный порт медиа', 'Источник не найден',
    'Этот адрес недоступен', 'Источник вернул пустую ссылку',
    'Источник не отдаёт файл. Открыть оригинал',
    'Файл слишком большой. Скачать у источника', 'Источник отвечает слишком долго',
    'Источник вернул пустой файл', 'Слишком много перенаправлений у источника',
    'Обновить поиск: ссылка устарела или недоступна', 'Сначала открыть видео',
    'Источник вернул неподдерживаемый файл',
    'Не удалось подготовить картинку для копирования',
    'Источник недоступен. Открыть оригинал',
    'Источник не отдаёт видеофайлом. Открыть оригинал',
}


def response_detail(path, payload):
    """Do not report query tokens, echoed validation inputs or arbitrary bodies."""
    if not isinstance(payload, dict):
        return ''
    detail = payload.get('detail', payload.get('error'))
    if path.startswith('/api/memes/online/') and isinstance(detail, str):
        if detail in SAFE_MEDIA_DETAILS or re.fullmatch(
                r'Источник временно недоступен \(HTTP (408|500|502|503|504)\). Открыть оригинал', detail):
            return detail
    if isinstance(detail, list):
        return 'Ошибка проверки параметров запроса'
    return ''


def api_tuple(record):
    return record['method'], record['path'], record['status'], record['ms']


def failure_text(record):
    return f"{record['path']}→{record['status']}" + (
        f" ({record['detail']})" if record['detail'] else '')


class RequestLog:
    def __init__(self):
        self.pending = {}
        self.records = []

    def start(self, key, method, url, phase, started):
        self.pending[key] = dict(method=method, path=urlsplit(url).path,
                                 phase=phase, started=started)

    def finish(self, key, status, finished, payload=None):
        record = self.pending.pop(key, None)
        if record is None:
            return None
        started = record.pop('started')
        record.update(status=status, ms=max(0, int((finished - started) * 1000)),
                      detail=response_detail(record['path'], payload))
        self.records.append(record)
        return record

    def discard(self, key):
        self.pending.pop(key, None)

    def for_phase(self, phase):
        return [record for record in self.records if record['phase'] == phase]

    def failures(self):
        result = {}
        for record in self.records:
            if not record.get('expected') and (record['status'] == 0 or record['status'] >= 400):
                result.setdefault(record['phase'], []).append(failure_text(record))
        return result

    def expire_pending(self, finished):
        for key in list(self.pending):
            record = self.finish(key, 0, finished)
            record['detail'] = 'Ответ не получен до завершения проверки'
