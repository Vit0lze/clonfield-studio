"""A cut entry selects one real picture timestamp for both picture and original sound."""
import array
import math
import subprocess

import pytest
from httpx import ASGITransport, AsyncClient

import cf_api
import cf_asset_graph as assets
import cf_cinema as cinema
import cf_factory


def make_take(path, video_length=1, audio_length=2):
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                    f"color=blue:s=160x160:r=10:d={video_length},drawbox=color=red:t=fill:enable='gte(t,0.1)'",
                    '-itsoffset', '0.1', '-f', 'lavfi', '-i', f'sine=f=440:r=48000:d={audio_length}',
                    '-map', '0:v', '-map', '1:a', '-c:v', 'libx264', '-threads', '1', '-c:a', 'pcm_s16le', str(path)], check=True)


def level(stem, start, length):
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', str(start), '-i', str(stem), '-t', str(length),
                                   '-ac', '1', '-f', 'f32le', '-'])
    samples = array.array('f', raw)
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_trim_between_frames_uses_same_start_for_picture_and_sound(tmp_path, monkeypatch, asgi_loop_tick):
    source = tmp_path / 'flash.mkv'
    make_take(source)
    base = tmp_path / 'studio'
    original = assets.publish(base, source, [tmp_path], kind='video')
    asset = original['version']['version_id']
    short = tmp_path / 'short.mkv'
    make_take(short, video_length=.2)
    alternate = assets.add_version(base, original['asset']['asset_id'], short, [tmp_path])['version']['version_id']
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    app = cf_api.build_app(base, base / 'output', lambda v: v == 'test', 'test')
    timeline = {'schema': 'Timeline.v1', 'size': [160, 160], 'fps': 24,
                'video': [{'id': 'flash', 'src': asset, 'dur': .75, 'speed': .25, 'source_audio': True}]}
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver',
                           headers={'Authorization': 'Bearer test'}) as client:
        project = (await client.post('/clonfield/api/cinema/projects', json={'title': 'Sincronia', 'timeline': timeline})).raise_for_status().json()
        assert project['shots'][0]['natural_s'] == pytest.approx(1)
        url = f"/clonfield/api/cinema/projects/{project['id']}/shots/flash"
        for value in [1, -1, True, '0.25']:
            assert (await client.post(url, json={'in': value})).status_code == 400
        result = (await client.post(url, json={'in': .05, 'expected_revision': project['revision']})).raise_for_status().json()
        assert result['shots'][0]['source_in_s'] == pytest.approx(.1)
        assert result['shots'][0]['in'] == .05
        assert (await client.post(url, json={'in': 0, 'expected_revision': project['revision']})).status_code == 409
        reset = (await client.post(url, json={'in': 0, 'expected_revision': result['revision']})).raise_for_status().json()
        assert 'in' not in reset['shots'][0]
        (await client.post(url, json={'in': .05})).raise_for_status()
        swapped = (await client.post(url, json={'version': alternate})).raise_for_status().json()['shots'][0]
        assert swapped['src'] == alternate and swapped['in'] == .05
        assert swapped['source_audio'] is True and swapped['speed'] == .25
        assert swapped['freeze_s'] == pytest.approx(.35)

    out = tmp_path / 'render'
    record = cinema.render(cinema.compose(result, result['cut']), base, out)
    pixel = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(out / record['film']['file']), '-vf', 'scale=1:1',
                                    '-frames:v', '1', '-threads', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'])
    assert pixel[0] > 160 and pixel[2] < 80
    assert level(out / record['stems'][2], .02, .07) > .01


def test_entry_inside_last_frame_can_hold_picture_without_extending_source_sound(tmp_path):
    source = tmp_path / 'last.mkv'
    make_take(source)
    version = assets.publish(tmp_path, source, [tmp_path], kind='video')['version']['version_id']
    project = cinema.create_project(tmp_path, 'Último quadro', timeline={'schema': 'Timeline.v1', 'size': [160, 160], 'fps': 24,
        'video': [{'id': 'last', 'src': version, 'dur': 1.25, 'source_audio': True}]})
    project = cinema.set_shot_in(tmp_path, project['id'], 'last', .99)
    out = tmp_path / 'render'
    record = cinema.render(cinema.compose(project, project['cut']), tmp_path, out)
    actual = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=nb_frames',
                                      '-of', 'csv=p=0', str(out / record['film']['file'])])
    assert int(actual) == record['frames'] == 30
    stem = out / record['stems'][2]
    assert level(stem, .02, .05) > .01
    assert level(stem, .2, .4) < .0001


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_take_swap_needs_explicit_permission_to_reset_trim_or_drop_sound(tmp_path, monkeypatch, asgi_loop_tick):
    full, short, partial = (tmp_path / name for name in ('full.mkv', 'short.mkv', 'partial.mkv'))
    make_take(full, video_length=3, audio_length=3)
    make_take(short, video_length=.5, audio_length=.7)
    make_take(partial, video_length=3, audio_length=1)
    base = tmp_path / 'studio'
    original = assets.publish(base, full, [tmp_path], kind='video')
    source = original['version']['version_id']
    asset = original['asset']['asset_id']
    short_id = assets.add_version(base, asset, short, [tmp_path])['version']['version_id']
    partial_id = assets.add_version(base, asset, partial, [tmp_path])['version']['version_id']
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    app = cf_api.build_app(base, base / 'output', lambda value: value == 'test', 'test')
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver/clonfield/api/',
                           headers={'Authorization': 'Bearer test'}) as client:
        async def project(options):
            timeline = {'schema': 'Timeline.v1', 'size': [160, 160], 'fps': 24,
                        'video': [{'id': 's', 'src': source, 'dur': 2, 'crop': [.1, .1, .8, .8], **options}]}
            made = (await client.post('cinema/projects', json={'title': 'Revisão', 'timeline': timeline})).raise_for_status().json()
            return made, f"cinema/projects/{made['id']}"

        original_loop, loop_url = await project({'in': 1.5, 'loop': True, 'speed': .5})
        req = {'version': short_id, 'expected_revision': original_loop['revision']}
        denied = await client.post(loop_url + '/shots/s', json=req)
        assert denied.status_code == 400 and 'início' in denied.json()['detail']
        assert (await client.get(loop_url)).json()['revision'] == original_loop['revision']
        changed = (await client.post(loop_url + '/shots/s', json={**req, 'reset_entry': True})).raise_for_status().json()
        shot, = changed['shots']
        assert shot['src'] == short_id and 'in' not in shot
        assert (shot['dur'], shot['speed'], shot['loop'], shot['crop']) == (2, .5, True, [.1, .1, .8, .8])
        undo = (await client.post(loop_url + '/history', json={'action': 'undo', 'expected_revision': changed['revision']})).raise_for_status().json()
        assert undo['shots'][0]['src'] == source and undo['shots'][0]['in'] == 1.5

        original_sound, sound_url = await project({'in': 1.5, 'source_audio': True})
        req = {'version': partial_id, 'expected_revision': original_sound['revision']}
        denied = await client.post(sound_url + '/shots/s', json=req)
        assert denied.status_code == 400 and 'não tem áudio original no trecho' in denied.json()['detail']
        assert (await client.get(sound_url)).json()['revision'] == original_sound['revision']
        changed = (await client.post(sound_url + '/shots/s', json={**req, 'reset_entry': True})).raise_for_status().json()
        shot, = changed['shots']
        assert shot['src'] == partial_id and shot['source_audio'] is True
        assert shot['source_audio_span'] == pytest.approx([.1, 1.1], abs=.002)
        assert shot['dur'] == 2 and shot['crop'] == [.1, .1, .8, .8]

        muted_base, muted_url = await project({'in': 1.5, 'source_audio': True})
        muted = (await client.post(muted_url + '/shots/s', json={
            'version': partial_id, 'mute_original': True, 'expected_revision': muted_base['revision'],
        })).raise_for_status().json()
        assert muted['shots'][0]['in'] == 1.5 and 'source_audio' not in muted['shots'][0]

    out = tmp_path / 'render'
    record = cinema.render(cinema.compose(changed, changed['cut']), base, out)
    stem = out / record['stems'][2]
    assert level(stem, .02, .05) < .0001
    assert level(stem, .3, .2) > .01
    assert level(stem, 1.2, .2) < .0001
