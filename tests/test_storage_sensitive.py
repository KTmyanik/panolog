from panolog.classifier import Category
from panolog.storage import Repository, connect
from panolog.storage.repository import text_hash


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def make():
    clock = Clock()
    return Repository(connect(":memory:"), clock=clock), clock


def add(repo, text, **kw):
    return repo.add_item(Category.TEXT, text_hash(text), text=text, **kw)[0]


def test_sensitive_fields_roundtrip():
    repo, _ = make()
    item = add(repo, "TC 10000000146", sensitive=True, masked_text="TC *********46")
    assert item.sensitive and item.masked_text == "TC *********46"
    assert not add(repo, "normal").sensitive


def test_masked_item_is_not_searchable_by_hidden_part():
    repo, _ = make()
    add(repo, "TC 10000000146", sensitive=True, masked_text="TC *********46")
    assert repo.list_items(Category.TEXT, "100000001") == []
    assert len(repo.list_items(Category.TEXT, "TC")) == 1
    assert len(repo.list_items(Category.TEXT, "46")) == 1


def test_auto_delete_after_ttl():
    repo, clock = make()
    add(repo, "gizli", sensitive=True, expires_at=clock.t + 60)
    clock.t += 59
    assert repo.purge_expired() == 0
    clock.t += 1
    assert repo.purge_expired() == 1
    assert repo.count() == 0


def test_recopy_restarts_countdown():
    repo, clock = make()
    add(repo, "gizli", sensitive=True, expires_at=clock.t + 60)
    clock.t += 50
    again = add(repo, "gizli", sensitive=True, expires_at=clock.t + 60)
    assert again.expires_at == clock.t + 60
    clock.t += 30
    assert repo.purge_expired() == 0
    assert repo.count() == 1


def test_pinning_cancels_auto_delete():
    repo, clock = make()
    item = add(repo, "gizli", sensitive=True, expires_at=clock.t + 60)
    repo.set_pinned(item.id, True)
    assert repo.get(item.id).expires_at is None
    clock.t += 3600
    assert repo.purge_expired() == 0
    # sabitlenmiş öğe yeniden kopyalanınca süre geri gelmez
    assert add(repo, "gizli", sensitive=True, expires_at=clock.t + 60).expires_at is None
    # sabitleme kaldırılınca da kendiliğinden süreli olmaz
    repo.set_pinned(item.id, False)
    assert repo.get(item.id).expires_at is None


def test_recopy_refreshes_sensitive_state():
    repo, _ = make()
    add(repo, "TC 10000000146")
    item = add(repo, "TC 10000000146", sensitive=True, masked_text="TC *********46")
    assert item.sensitive and item.masked_text == "TC *********46"
    assert repo.count() == 1


def test_recopy_after_enabling_masking_hides_secret_from_search():
    repo, _ = make()
    add(repo, "TC 10000000146")
    add(repo, "TC 10000000146", sensitive=True, masked_text="TC *********46")
    assert repo.list_items(Category.TEXT, "100000001") == []
    assert len(repo.list_items(Category.TEXT, "TC")) == 1
    add(repo, "TC 10000000146")  # maskeleme kapatıldı: yeniden aranabilir
    assert len(repo.list_items(Category.TEXT, "100000001")) == 1


def test_link_title_does_not_expose_masked_part():
    repo, _ = make()
    url = "https://ornek.com/?token=gizli456"
    kw = dict(text=url, sensitive=True, masked_text="https://ornek.com/?token=********")
    item = repo.add_item(Category.LINK, text_hash(url), **kw)[0]
    repo.set_link_meta(item.id, "Işık Sayfası", None)
    repo.add_item(Category.LINK, text_hash(url), **kw)  # yeniden kopyalama başlığı düşürmez
    assert repo.list_items(Category.LINK, "gizli456") == []
    assert len(repo.list_items(Category.LINK, "ışık")) == 1


def test_upgrade_cleans_secrets_left_in_search_text(tmp_path):
    path = tmp_path / "eski.db"
    conn = connect(path)
    repo = Repository(conn)
    item = add(repo, "TC 10000000146", sensitive=True, masked_text="TC *********46")
    conn.execute("UPDATE items SET search_text = 'tc 10000000146' WHERE id = ?", (item.id,))
    conn.execute("ALTER TABLE items DROP COLUMN restored_at")
    conn.execute("PRAGMA user_version = 9")
    conn.commit()
    conn.close()
    repo = Repository(connect(path))
    assert repo.list_items(Category.TEXT, "100000001") == []
    assert len(repo.list_items(Category.TEXT, "tc")) == 1
