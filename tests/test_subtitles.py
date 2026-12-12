import pytest
import cf_subtitles as subs


def test_order_clamp_overlap_copy_and_unicode():
    cues = [{'start': 1, 'end': 3, 'text': "d'água <azul>", 'timing': 'manual'},
            {'start': -.5, 'end': 1.5, 'text': 'Olá\nmundo'},
            {'start': 9, 'end': 10, 'text': 'fora'}]
    result = subs.normalize(cues, 2, clamp=True)
    assert [(x['start'], x['end']) for x in result] == [(0, 1.5), (1, 2)]
    assert cues[0]['end'] == 3
    assert result[1] is not cues[0] and result[1]['timing'] == 'manual'
    assert "d'água &lt;azul&gt;" in subs.serialize(result, 'vtt')
    assert subs.serialize(result, 'srt').startswith('1\n00:00:00,000 --> 00:00:01,500')
    assert subs.serialize(result, 'vtt').startswith('WEBVTT\n\n')


@pytest.mark.parametrize('cue', [
    {'start': 0, 'end': 1, 'text': ''}, {'start': 0, 'end': 1, 'text': 'x\0y'},
    {'start': 0, 'end': 1, 'text': 'x' * 501}, {'start': True, 'end': 1, 'text': 'x'},
    {'start': 0, 'end': float('nan'), 'text': 'x'}, {'start': 1, 'end': 1, 'text': 'x'},
    {'start': -.1, 'end': 1, 'text': 'x'}, {'start': 0, 'end': 3, 'text': 'x'},
])
def test_invalid_cues(cue):
    with pytest.raises(ValueError):
        subs.normalize([cue], 2)


def test_millisecond_rounding_and_blank_lines():
    with pytest.raises(ValueError, match='milissegundos'):
        subs.serialize([{'start': .0001, 'end': .0002, 'text': 'a'}], 'srt')
    out = subs.serialize([{'start': 3599.9996, 'end': 3600.2, 'text': 'A\n\nB & C'}], 'vtt')
    assert '01:00:00.000 --> 01:00:00.200\nA\nB &amp; C' in out


def test_parse_srt_and_vtt_bom_entities_notes_and_identifiers():
    srt = "\ufeff1\r\n00:00:00,100 --> 00:00:01,200\r\nd'água &lt;azul&gt; &amp; sol\r\n"
    expected = [{'start': .1, 'end': 1.2, 'text': "d'água <azul> & sol"}]
    assert subs.parse(srt, 'srt') == expected
    assert subs.parse(subs.serialize(expected, 'srt'), 'srt') == expected
    vtt = ('\ufeffWEBVTT\r\n\r\nNOTE editorial\r\nignore isto\r\n\r\n'
           'STYLE\r\n::cue { color: red }\r\n\r\nREGION\r\nid:principal\r\n\r\n'
           'fala-1\r\n00:00.100 --> 00:01.200 align:start\r\n'
           "d'água &lt;azul&gt; &amp; sol\r\n")
    assert subs.parse(vtt, 'vtt') == expected
    assert subs.parse(subs.serialize(expected, 'vtt'), 'vtt') == expected


@pytest.mark.parametrize('text,format', [
    ('WEBVTT\n\n00:61.000 --> 01:00.000\nx', 'vtt'),
    ('WEBVTT\n\n00:00.000 --> 00:00.000\nx', 'vtt'),
    ('1\n00:00:00.000 --> 00:00:01.000\nx', 'srt'),
    ('sem cabeçalho\n\n00:00.000 --> 00:01.000\nx', 'vtt'),
    ('1\n00:00:00,000 --> 00:00:01,000\n', 'srt'),
    ('WEBVTT\n\nNOTE sem legendas', 'vtt'),
    ('', 'srt'),
])
def test_parse_invalid_blocks(text, format):
    with pytest.raises(ValueError):
        subs.parse(text, format)
