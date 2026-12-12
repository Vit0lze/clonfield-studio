"""Recovery reconciles interrupted exports without changing editorial revisions."""
import pytest

import cf_cinema as cinema


def test_missing_job_is_failed_without_losing_last_good(tmp_path):
    project = cinema.create_project(tmp_path, 'Test')
    pid = project['id']
    cinema.begin_export(tmp_path, project, 'job_good', ['principal'])
    cinema.finish_export(tmp_path, pid, 'job_good', 'concluído')
    snapshot = cinema.load_project(tmp_path, pid)
    cinema.begin_export(tmp_path, snapshot, 'job_missing', ['principal'])
    before = cinema.load_project(tmp_path, pid)
    recovered = cinema.recover_exports(tmp_path, pid, lambda _: None)
    entry = recovered['exports'][-1]
    assert entry['status'] == 'falhou' and 'não foi encontrado' in entry['message']
    assert recovered['last_good'] == 'job_good' and recovered['revision'] == before['revision']
    assert cinema.load_project(tmp_path, pid)['exports'][-1]['status'] == 'falhou'


def test_active_export_remains_and_completed_job_recovers(tmp_path):
    project = cinema.create_project(tmp_path, 'Test')
    pid = project['id']
    cinema.begin_export(tmp_path, project, 'job_a', ['principal'])
    cinema.begin_export(tmp_path, project, 'job_b', ['principal'])
    states = {'job_a': {'status': 'concluído', 'finished': 100}, 'job_b': {'status': 'executando'}}
    recovered = cinema.recover_exports(tmp_path, pid, states.get)
    assert recovered['exports'][0]['status'] == 'concluído' and recovered['last_good'] == 'job_a'
    assert recovered['exports'][1]['status'] == 'na fila'
    states['job_b'] = {'status': 'cancelado', 'message': 'cancelado', 'finished': 200}
    recovered = cinema.recover_exports(tmp_path, pid, states.get)
    assert recovered['exports'][1]['status'] == 'cancelado' and recovered['last_good'] == 'job_a'


def test_invalid_job_status_does_not_write_partial_reconciliation(tmp_path):
    project = cinema.create_project(tmp_path, 'Test')
    pid = project['id']
    cinema.begin_export(tmp_path, project, 'job_a', ['principal'])
    cinema.begin_export(tmp_path, project, 'job_b', ['principal'])
    with pytest.raises(ValueError, match='desconhecido'):
        cinema.recover_exports(tmp_path, pid, lambda job: None if job == 'job_a' else {'status': 'unknown'})
    assert all(entry['status'] == 'na fila' for entry in cinema.load_project(tmp_path, pid)['exports'])


def test_recovers_legacy_success_recorded_before_job_publication(tmp_path):
    project = cinema.create_project(tmp_path, 'Test')
    pid = project['id']
    for ident, finished in [('job_first', 10), ('job_incomplete', 20)]:
        cinema.begin_export(tmp_path, project, ident, ['principal'])
        cinema.finish_export(tmp_path, pid, ident, 'concluído', summary={'principal': {}}, finished=finished)
    states = {'job_first': {'status': 'concluído'}, 'job_incomplete': {'status': 'falhou', 'finished': 30}}
    recovered = cinema.recover_exports(tmp_path, pid, states.get)
    assert recovered['last_good'] == 'job_first'
    assert recovered['exports'][-1]['status'] == 'falhou'
    assert 'summary' not in recovered['exports'][-1]
