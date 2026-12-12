"""Direction edits persist as one revision and apply through FFmpeg."""
import subprocess

import pytest
from httpx import ASGITransport, AsyncClient

import cf_api
import cf_asset_graph as assets
import cf_cinema as cinema
import cf_factory


@pytest.mark.anyio
@pytest.mark.parametrize('anyio_backend', ['asyncio'])
async def test_direction_edit_includes_fade_after_source_ends(tmp_path, monkeypatch, asgi_loop_tick):
    source = tmp_path / 'white.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=white:s=160x160:r=24:d=0.5',
                    '-c:v', 'libx264', str(source)], check=True)
    base = tmp_path / 'studio'
    version = assets.publish(base, source, [tmp_path], kind='video')['version']['version_id']
    timeline = {'schema': 'Timeline.v1', 'size': [160, 160], 'fps': 24,
                'video': [{'id': 'white', 'src': version, 'dur': 2}, {'id': 'black', 'src': {'color': 'black'}, 'dur': .5}]}
    monkeypatch.setattr(cf_factory, 'configure', lambda _: None)
    app = cf_api.build_app(base, base / 'output', lambda v: v == 'test', 'test')
    out = tmp_path / 'render'
    before = cinema.render(timeline, base, out)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver',
                           headers={'Authorization': 'Bearer test'}) as client:
        route = '/clonfield/api/cinema/projects'
        project = (await client.post(route, json={'title': 'Direção', 'timeline': timeline})).raise_for_status().json()
        shot = f"{route}/{project['id']}/shots/white"
        for direction in ({'push': .51}, {'speed': None}, {'fade_out': 3}, {'look': []}, {'loop': 'sim'}):
            assert (await client.post(shot, json={'direction': direction})).status_code == 400
        edited = {'fade_out': .5, 'fade_in': .25, 'push': .1, 'speed': 2, 'look': 'dusk'}
        project = (await client.post(shot, json={'direction': edited, 'expected_revision': project['revision']})).raise_for_status().json()
        assert all(project['shots'][0][key] == value for key, value in edited.items())
        assert project['revision'] == 2
        assert (await client.post(shot, json={'direction': {'look': 'none'}, 'expected_revision': 1})).status_code == 409
    result = cinema.render(cinema.compose(project, project['cut']), base, out)
    assert result['frames'] == 60
    assert result['segments'][0]['key'] != before['segments'][0]['key']
    assert 'video:black' in result['reused']
    movie = out / result['film']['file']

    def level(when):
        rgb = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', str(when), '-i', str(movie), '-vf', 'scale=1:1',
                                      '-frames:v', '1', '-threads', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'])
        return sum(rgb) / len(rgb)

    assert level(0) < 10 and level(1.4) > 220 and level(1.95) < 30
    timeline['video'][0].update(loop=True, pingpong=True)
    with pytest.raises(ValueError, match='repetição ou pingpong'):
        cinema.validate(timeline, base)
