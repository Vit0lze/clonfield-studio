"""Saved comparisons and catalog variants must not disappear silently."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import cf_compare
import cf_library


def test_corrupt_comparison_history_is_preserved(tmp_path):
    path = tmp_path / 'history.json'
    path.write_text('{broken')
    with pytest.raises(ValueError, match='preservado'):
        cf_compare.append_history(path, {'model': 'a'})
    assert path.read_text() == '{broken'


def test_concurrent_comparison_history_appends_are_not_lost(tmp_path):
    path = tmp_path / 'history.json'
    gate = threading.Barrier(2)
    def add(name):
        gate.wait(timeout=5)
        cf_compare.append_history(path, {'model': name})
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(add, 'a'), pool.submit(add, 'b')
        first.result(timeout=5)
        second.result(timeout=5)
    assert {item['model'] for item in json.loads(path.read_text())} == {'a', 'b'}
    assert not list(tmp_path.glob('*.part'))


def test_library_shows_every_lora_file():
    files = [{'file': i, 'name': f'variant-{i}.safetensors', 'size_bytes': 100 + i} for i in range(8)]
    card = {'files': files, 'model': 1, 'version': 2, 'title': 'Model', 'stats': {}}
    cards = cf_library.lora_card_items(card, 'qwen21', {'card_cover': lambda _: None}, [])
    assert len(cards) == len(files)
    assert {item['variant']['file_id'] for item in cards} == set(range(8))
