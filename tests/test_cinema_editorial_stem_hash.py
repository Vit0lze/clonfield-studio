"""The ZIP must contain the stem bytes recorded by the render."""
import hashlib
import json
import zipfile

import pytest

import cf_cinema


def test_stem_sha_rejects_mutation_without_replacing_previous_zip(tmp_path):
    base, out = tmp_path / 'studio', tmp_path / 'out'
    cache = base / 'cinema' / 'cache' / 'segments'
    cache.mkdir(parents=True)
    out.mkdir()
    key = 'a' * 16
    (cache / f'{key}.mp4').write_bytes(b'picture')
    master = cache.parent / 'stems' / f'mix-{key}.wav'
    master.parent.mkdir()
    master.write_bytes(b'master')
    files = [f'{track}.wav' for track in cf_cinema.TRACKS]
    hashes = {}
    for name in files:
        (out / name).write_bytes(name.encode())
        hashes[name] = hashlib.sha256(name.encode()).hexdigest()
    record = {
        'timeline': {'video': [{'id': 'shot', 'src': {'color': 'red'}, 'dur': 1}], 'fps': 24},
        'film': {'file': 'film.mp4'},
        'segments': [{'shot': 'shot', 'key': key, 'src': {'color': 'red'}, 'frames': 24,
                      'sha256': hashlib.sha256(b'picture').hexdigest()}],
        'stems': files, 'stem_sha256': hashes,
        'master': {'key': key, 'sha256': hashlib.sha256(master.read_bytes()).hexdigest()},
    }
    package = cf_cinema.editorial_package(base, record, out)
    original = package.read_bytes()
    with zipfile.ZipFile(package) as archive:
        timeline = json.loads(archive.read('timeline-remix.otio'))
        for track, name in zip(timeline['tracks']['children'][1:], files, strict=True):
            clip = track['children'][0]
            ref = clip['media_references'][clip['active_media_reference_key']]['target_url']
            assert hashlib.sha256(archive.read(ref)).hexdigest() == hashes[name]
            assert clip['metadata']['clonfield']['sha256'] == hashes[name]
    master.write_bytes(b'tampered master')
    with pytest.raises(ValueError, match='mudou'):
        cf_cinema.editorial_package(base, record, out)
    assert package.read_bytes() == original
    master.write_bytes(b'master')
    (out / files[0]).write_bytes(b'tampered')
    with pytest.raises(ValueError, match='mudou'):
        cf_cinema.editorial_package(base, record, out)
    assert package.read_bytes() == original
    assert not list(out.glob('.*.part'))
    del record['stem_sha256']
    with pytest.raises(ValueError, match='SHA-256'):
        cf_cinema.editorial_package(base, record, out)
    assert package.read_bytes() == original
