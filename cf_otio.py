"""Serialize an editorial OTIO timeline without requiring the OTIO SDK.

Media paths are relative to the location of the resulting .otio file. The
caller is responsible for placing the rendered clips and stems there.
"""
import copy
import math
from pathlib import PurePosixPath
from urllib.parse import quote


def _url(path):
    if not isinstance(path, str) or not path or '\\' in path or '\x00' in path:
        raise ValueError('O caminho da mídia deve ser relativo e seguro.')
    parts = path.split('/')
    if any(part in ('', '.', '..') for part in parts) or ':' in parts[0]:
        raise ValueError('O caminho da mídia deve ser relativo e seguro.')
    return quote(str(PurePosixPath(path)), safe='/')


def _time(value, fps):
    return {'OTIO_SCHEMA': 'RationalTime.1', 'rate': fps, 'value': value}


def _range(frames, fps, start=0):
    return {'OTIO_SCHEMA': 'TimeRange.1', 'start_time': _time(start, fps),
            'duration': _time(frames, fps)}


def _clip(item, frames, fps, trim_in=0, trim_out=0):
    ref = {'OTIO_SCHEMA': 'ExternalReference.1', 'name': '', 'metadata': {},
           'available_range': _range(frames, fps), 'available_image_bounds': None,
           'target_url': _url(item['path'])}
    metadata = copy.deepcopy(item.get('metadata', {}))
    if not isinstance(metadata, dict):
        raise ValueError('Os metadados da tomada devem ser um objeto.')
    return {'OTIO_SCHEMA': 'Clip.2', 'name': item['name'],
            'metadata': {'clonfield': metadata}, 'source_range': _range(frames - trim_in - trim_out, fps, trim_in),
            'effects': [], 'markers': [], 'enabled': True,
            'media_references': {'DEFAULT_MEDIA': ref},
            'active_media_reference_key': 'DEFAULT_MEDIA'}


def _track(name, kind, children):
    return {'OTIO_SCHEMA': 'Track.1', 'name': name, 'metadata': {},
            'source_range': None, 'effects': [], 'markers': [], 'enabled': True,
            'kind': kind, 'children': children}


def build(name, fps, picture, sound):
    """Build a Timeline.1, with optional overlaps on incoming picture clips."""
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not math.isfinite(fps) or fps <= 0:
        raise ValueError('FPS deve ser positivo e finito.')
    if not isinstance(name, str) or not isinstance(picture, list) or not picture or not isinstance(sound, list):
        raise ValueError('Informe nome, tomadas e lista de faixas de áudio válidos.')
    lengths, overlaps = [], []
    for item in picture:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str):
            raise ValueError('Tomada inválida.')
        frames = item.get('frames')
        if isinstance(frames, bool) or not isinstance(frames, int) or frames <= 0:
            raise ValueError('Cada tomada deve ter um número positivo inteiro de quadros.')
        if 'path' not in item:
            raise ValueError('Caminho da tomada ausente.')
        overlap = item.get('dissolve_frames', 0)
        if type(overlap) is not int or overlap < 0:
            raise ValueError('A dissolvência precisa de um número inteiro de quadros.')
        lengths.append(frames)
        overlaps.append(overlap)
    if overlaps[0]:
        raise ValueError('O primeiro plano precisa começar com um corte.')
    clips = []
    for index, (item, frames, incoming) in enumerate(zip(picture, lengths, overlaps)):
        outgoing = overlaps[index + 1] if index + 1 < len(overlaps) else 0
        if incoming + outgoing >= frames:
            raise ValueError('Cada tomada precisa ter ao menos um quadro fora das dissolvências.')
        before = incoming // 2
        if incoming:
            clips.append({'OTIO_SCHEMA': 'Transition.1', 'name': 'Dissolvência',
                          'metadata': {'clonfield': {'dissolve_frames': incoming}},
                          'transition_type': 'SMPTE_Dissolve',
                          'in_offset': _time(before, fps), 'out_offset': _time(incoming - before, fps)})
        clips.append(_clip(item, frames, fps, trim_in=before, trim_out=outgoing - outgoing // 2))
    total = sum(lengths) - sum(overlaps)
    tracks = [_track('Picture', 'Video', clips)]
    for item in sound:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str) or 'path' not in item:
            raise ValueError('Faixa de áudio inválida.')
        tracks.append(_track(item['name'], 'Audio', [_clip(item, total, fps)]))
    stack = {'OTIO_SCHEMA': 'Stack.1', 'name': 'tracks', 'metadata': {},
             'source_range': None, 'effects': [], 'markers': [], 'enabled': True,
             'children': tracks}
    return {'OTIO_SCHEMA': 'Timeline.1', 'name': name, 'metadata': {},
            'global_start_time': None, 'tracks': stack}
