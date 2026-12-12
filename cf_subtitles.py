"""Validated, editable subtitle cues and UTF-8 SRT/WebVTT serialization.

Times are seconds from the beginning of the film. Overlapping cues are kept
as separate cues; ordering is by start, then end, preserving ties. VTT and SRT
texts are escaped as literal text, never interpreted as markup.
"""
import html
import math
import re

MAX_CUES = 10000
MAX_TEXT = 500


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{label} deve ser um número finito.')
    try:
        result = float(value)
    except OverflowError:
        raise ValueError(f'{label} deve ser um número finito.') from None
    if not math.isfinite(result):
        raise ValueError(f'{label} deve ser um número finito.')
    return result


def normalize(cues, duration, *, clamp=False):
    """Return ordered cue copies; clamp clips times to the film and drops empty spans."""
    duration = _number(duration, 'Duração')
    if duration < 0 or not isinstance(clamp, bool):
        raise ValueError('Duração ou opção de ajuste inválida.')
    if not isinstance(cues, list) or len(cues) > MAX_CUES:
        raise ValueError(f'Informe uma lista com até {MAX_CUES} legendas.')
    result = []
    for cue in cues:
        if not isinstance(cue, dict):
            raise ValueError('Legenda inválida.')
        start, end = _number(cue.get('start'), 'Início'), _number(cue.get('end'), 'Fim')
        text = cue.get('text')
        if not isinstance(text, str) or len(text) > MAX_TEXT or '\x00' in text or not text.strip():
            raise ValueError(f'Texto da legenda deve ter de 1 a {MAX_TEXT} caracteres e não conter NUL.')
        try:
            text.encode('utf-8')
        except UnicodeEncodeError:
            raise ValueError('Texto da legenda não pôde ser codificado em UTF-8.') from None
        if end <= start:
            raise ValueError('Fim da legenda deve ser posterior ao início.')
        if clamp:
            start, end = max(0., start), min(duration, end)
            if end <= start:
                continue
        elif start < 0 or end > duration:
            raise ValueError('Legenda fora da duração do filme.')
        if round(start * 1000) >= round(end * 1000):
            if clamp:
                continue
            raise ValueError('Legenda curta demais para precisão de milissegundos.')
        item = dict(start=start, end=end, text=text)
        if 'timing' in cue:
            if cue['timing'] not in ('manual', 'voice_clip'):
                raise ValueError('Origem de tempo da legenda inválida.')
            item['timing'] = cue['timing']
        result.append(item)
    return sorted(result, key=lambda item: (item['start'], item['end']))


def _timestamp(value, separator):
    ms = round(value * 1000)
    hours, rem = divmod(ms, 3600000)
    minutes, rem = divmod(rem, 60000)
    seconds, millis = divmod(rem, 1000)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}{separator}{millis:03d}'


def parse(text, format):
    """Read SRT or WebVTT cues, retaining the timings and plain text.

    Tags are treated as literal text, not formatting. Entities are decoded once.
    """
    if format not in ('srt', 'vtt'):
        raise ValueError('Formato de legenda deve ser srt ou vtt.')
    if not isinstance(text, str) or len(text) > 8_000_000 or '\x00' in text:
        raise ValueError('Arquivo de legenda inválido ou grande demais.')
    text = text.removeprefix('\ufeff').replace('\r\n', '\n').replace('\r', '\n')
    if format == 'vtt':
        header, _, text = text.partition('\n')
        if header != 'WEBVTT' and not header.startswith('WEBVTT '):
            raise ValueError('Cabeçalho WEBVTT ausente ou inválido.')
        if text and not text.startswith('\n'):
            raise ValueError('Cabeçalho WEBVTT precisa terminar com uma linha vazia.')
    blocks = re.split(r'\n[ \t]*\n+', text.strip()) if text.strip() else []
    pattern = r'(?:[0-9]{2,8}:)?[0-5][0-9]:[0-5][0-9][.,][0-9]{3}'
    timestamp = re.compile(r'(?:(\d+):)?(\d+):(\d+)([.,])(\d+)')

    def seconds(value):
        hours, minutes, secs, sep, millis = timestamp.fullmatch(value).groups()
        if format == 'srt' and (hours is None or sep != ','):
            raise ValueError('Tempo SRT inválido.')
        if format == 'vtt' and sep != '.':
            raise ValueError('Tempo WebVTT inválido.')
        return int(hours or 0) * 3600 + int(minutes) * 60 + int(secs) + int(millis) / 1000

    cues = []
    for block in blocks:
        lines = block.split('\n')
        if format == 'vtt' and (re.match(r'^NOTE(?:[ \t]|$)', lines[0])
                                or (not cues and lines[0] in ('STYLE', 'REGION')
                                    and '-->' not in block)):
            continue
        if '-->' not in lines[0]:
            if len(lines) < 2 or '-->' not in lines[1]:
                raise ValueError('Bloco de legenda sem tempos válidos.')
            if format == 'srt' and not lines[0].strip().isdigit():
                raise ValueError('Índice SRT inválido.')
            lines = lines[1:]
        timing = re.fullmatch(rf'\s*({pattern})\s+-->\s+({pattern})(?:[ \t]+[^\n]+)?\s*', lines[0])
        if not timing:
            raise ValueError('Tempo de legenda inválido.')
        start, end = timing.groups()
        cues.append({'start': seconds(start), 'end': seconds(end), 'text': html.unescape('\n'.join(lines[1:]))})
        if len(cues) > MAX_CUES:
            raise ValueError(f'Informe até {MAX_CUES} legendas.')
    if not cues:
        raise ValueError('O arquivo precisa conter ao menos uma legenda.')
    return normalize(cues, max(cue['end'] for cue in cues))


def _cue_text(text):
    # Blank lines terminate a cue in SRT and WebVTT.
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    return '\n'.join(line for line in text.split('\n') if line.strip())


def serialize(cues, format):
    """Serialize validated cues; reject spans that collapse at millisecond precision."""
    if format not in ('srt', 'vtt'):
        raise ValueError('Formato de legenda deve ser srt ou vtt.')
    if not isinstance(cues, list):
        raise ValueError('Informe uma lista de legendas.')
    # Validate at serialization too; no dependency on callers having normalized.
    maximum = max((_number(c.get('end'), 'Fim') for c in cues if isinstance(c, dict)), default=0)
    ordered = normalize(cues, max(maximum, .001))
    separator = ',' if format == 'srt' else '.'
    blocks = []
    for index, cue in enumerate(ordered, 1):
        start, end = (_timestamp(cue[k], separator) for k in ('start', 'end'))
        text = html.escape(_cue_text(cue['text']), quote=False)
        blocks.append(f'{index}\n{start} --> {end}\n{text}')
    return ('WEBVTT\n\n' if format == 'vtt' else '') + ('\n\n'.join(blocks) + '\n' if blocks else '')


def timed_text(cues):
    """Build disjoint display spans for a single MP4 text track."""
    changes = {}
    for index, cue in enumerate(cues):
        time_in, time_out = (round(cue[key] * 1000) for key in ('start', 'end'))
        body = _cue_text(cue['text'])
        changes.setdefault(time_in, []).append((index, body))
        changes.setdefault(time_out, []).append((index, None))
    active, spans = {}, []
    previous = 0
    active_bytes = total_bytes = 0
    for time, events in sorted(changes.items()):
        if active and time > previous:
            total_bytes += active_bytes
            # A tx3g sample has a 16-bit length field. Bound the whole temporary conversion too.
            if active_bytes > 65535 or total_bytes > 16 * 1024**2:
                raise ValueError('Sobreposições extensas excedem a faixa de texto do MP4.')
            text = '\n'.join(active[index][0] for index in sorted(active))
            spans.append((previous, time, text))
        for index, body in events:
            if body is None:
                _, size = active.pop(index)
                active_bytes -= size
            else:
                size = len(body.encode('utf-8')) + 1
                active[index] = (body, size)
                active_bytes += size
        previous = time
    vtt = 'WEBVTT\n\n' + '\n\n'.join(
        f'{_timestamp(start / 1000, ".")} --> {_timestamp(end / 1000, ".")}\n{html.escape(body, quote=False)}'
        for start, end, body in spans
    ) + '\n'
    return spans, vtt
