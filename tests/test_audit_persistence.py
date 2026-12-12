import pytest

import cf_cast
import cf_favorites
import cf_asset_graph


@pytest.mark.parametrize("damage", [b"{", b"[]\x00", b'{"items":[]}'])
def test_cast_mutation_never_overwrites_an_unreadable_index(tmp_path, damage):
    path = cf_cast.folder(tmp_path) / "cast.json"
    path.parent.mkdir()
    path.write_bytes(damage)
    with pytest.raises(ValueError, match="Elenco"):
        cf_cast.add(tmp_path, "Marina")
    assert path.read_bytes() == damage


@pytest.mark.parametrize("damage", [b"{", b"42", b'[{"kind":[],"id":"app"}]'])
def test_favorite_mutation_never_overwrites_an_unreadable_index(tmp_path, damage):
    path = cf_favorites.path(tmp_path)
    path.write_bytes(damage)
    with pytest.raises(ValueError, match="Favoritos"):
        cf_favorites.toggle(tmp_path, "app", "storyboard")
    assert path.read_bytes() == damage


def test_deduplication_refuses_same_size_corrupt_blob(tmp_path):
    source = tmp_path / "imagem.png"
    source.write_bytes(b"original")
    published = cf_asset_graph.publish(tmp_path, source, [tmp_path])
    version = published["version"]
    blob = cf_asset_graph.blob_path(tmp_path, version)
    blob.chmod(0o644)
    blob.write_bytes(b"alterado")
    assert not cf_asset_graph.verify(tmp_path, version["version_id"])
    with pytest.raises(ValueError, match="corrompido"):
        cf_asset_graph.publish(tmp_path, source, [tmp_path])
    assert blob.read_bytes() == b"alterado"
    blob.write_bytes(b"curto")
    assert cf_asset_graph.resolve_ref(tmp_path, version["version_id"]) is None
