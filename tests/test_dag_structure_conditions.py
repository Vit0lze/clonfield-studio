"""Structural errors and inactive branches are rejected or skipped before work."""
from types import SimpleNamespace

import pytest

import cf_apps
import cf_capabilities
import cf_dag
import cf_tiers


@pytest.fixture
def world(tmp_path):
    tier = cf_tiers.detect()
    registry = cf_capabilities.Registry(cf_apps.registry(), tier)
    return registry, cf_dag.Env(tmp_path, tmp_path / 'out', tier, lambda _: None)


class Context:
    control = SimpleNamespace(cancelled=False)
    def check(self):
        pass
    def progress(self, *args, **kwargs):
        pass


@pytest.mark.parametrize('graph', [None, {'nodes': [None]}, {'nodes': [{'id': 'a', 'cap': 'sweep', 'inputs': []}]},
                                   {'nodes': [{'id': 'a', 'cap': 'sweep', 'bind': []}]},
                                   {'nodes': [{'id': 'a', 'cap': 'sweep', 'each': []}]},
                                   {'nodes': [{'id': 'a', 'cap': {}}]},
                                   {'nodes': [{'id': 'a', 'cap': 'sweep', 'when': {'from': 'a.values', 'gte': '3'}}]},
                                   {'nodes': [{'id': 'a', 'cap': 'text_join', 'inputs': {'texts': [{'media': []}]}}]}])
def test_bad_structure_is_reported(world, graph):
    registry, env = world
    pinned, _ = env.pin_media(graph)
    assert not cf_dag.validate(pinned, registry, env.tier, env.resolve_media)['ok']


def test_each_requires_source_and_required_lists_cannot_be_empty(world):
    registry, env = world
    for node in ({'id': 'x', 'cap': 'text_template', 'each': 'text'},
                 {'id': 'x', 'cap': 'text_template', 'each': 'text', 'inputs': {'text': []}},
                 {'id': 'x', 'cap': 'text_join', 'inputs': {'texts': []}}):
        report = cf_dag.validate({'nodes': [node]}, registry, env.tier, env.resolve_media)
        assert not report['ok']


def test_false_condition_skips_invalid_runtime_binding(world):
    registry, env = world
    graph = {'nodes': [
        {'id': 'plan', 'cap': 'resolution_plan'},
        {'id': 'branch', 'cap': 'text_template',
         'when': {'from': 'plan.plan', 'equals': None},
         'bind': {'text': {'from': 'plan.plan', 'path': 'missing.field'}}},
    ]}
    assert cf_dag.validate(graph, registry, env.tier, env.resolve_media)['ok']
    run = cf_dag.execute(graph, registry, env, Context())
    assert run['status'] == 'concluído'
    assert run['nodes']['branch']['status'] == 'ignorado'


def test_each_on_a_scalar_binding_runs_once(world):
    registry, env = world
    graph = {'nodes': [
        {'id': 'subject', 'cap': 'text_template', 'params': {'text': 'uma rua'}},
        {'id': 'shot', 'cap': 'text_template', 'each': 'text',
         'params': {'template': 'Plano aberto de {text}'},
         'bind': {'text': 'subject.text'}},
    ]}
    run = cf_dag.execute(graph, registry, env, Context())
    assert run['status'] == 'concluído'
    step = run['nodes']['shot']
    assert step['items'] == 1
    assert [item['value'] for item in step['outputs']['text']] == ['Plano aberto de uma rua']
