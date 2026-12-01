import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from sartale import run_pipeline
from sartale.lakes import Lake


def _lake(i):
    return Lake(id=i, name=i, lon=1.0, lat=1.0, coord_source="t", outline=None, role="watch",
                downstream=None, downstream_source=None)


def _row(date):
    return {"granule": "G", "url": "https://signed.test/secret", "date": date, "start": date + "T00:00:00+00:00",
            "track": "156", "direction": "A", "frame": "020", "mode": "4005", "crid": "P05023"}


def test_fetch_all_continues_past_a_failing_pass(tmp_path, capsys):
    doc = {"a": {"156A": [_row("2026-07-01"), _row("2026-07-02")]}, "b": {"156A": [_row("2026-07-03")]}}

    def fake(lake, passes, out, session, stats):
        if lake.id == "a" and passes[0].date == "2026-07-01":
            raise ConnectionError("https://signed.test/secret dropped")
        stats["fetched"] = stats.get("fetched", 0) + 1_000_000
        return [tmp_path / "x.npz"]

    failures = run_pipeline.fetch_all([_lake("a"), _lake("b")], doc, tmp_path, None, fetch=fake)
    out = capsys.readouterr().out
    assert failures == ["a 2026-07-01 156A: ConnectionError"]
    assert "b: 1/1 passes cached" in out and "a: 1/2 passes cached" in out
    assert "secret" not in out and "1 passes failed" in out


def test_fetch_takes_at_most_n_new_lakes_per_run(tmp_path, capsys):
    """A new lake (no cached window yet) waits when the run already took `max_new_lakes`; a lake with windows is
    always fetched (its new passes)."""
    from sartale.remote import cache_path

    old = _lake("old")
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "2026-06-30_156A_P05023.npz").write_bytes(b"x")
    lakes_15_new = [_lake(f"n{i:02d}") for i in range(15)]
    doc = {lk.id: {"156A": [_row("2026-07-01")]} for lk in [old, *lakes_15_new]}
    written = []

    def fake_fetch(lake, passes, out, session, stats):
        paths = [cache_path(out, lake.id, p) for p in passes]
        written.extend(paths)
        return paths

    run_pipeline.fetch_all([old, *lakes_15_new], doc, tmp_path, session=None, fetch=fake_fetch, max_new_lakes=12)
    assert {p.parent.name for p in written} == {"old", *(f"n{i:02d}" for i in range(12))}
    assert "3 new lakes wait for the next run" in capsys.readouterr().out
    written.clear()
    run_pipeline.fetch_all(lakes_15_new, doc, tmp_path, session=None, fetch=fake_fetch, max_new_lakes=None)
    assert len({p.parent.name for p in written}) == 15


def test_lakes_fetch_cli_passes_max_new_lakes(tmp_path, monkeypatch):
    import json
    seen = {}
    monkeypatch.setattr(run_pipeline, "fetch_all", lambda lakes, doc, out, session, **kw: seen.update(kw) or [])
    monkeypatch.setattr(run_pipeline, "load_lakes", lambda p: [])
    passes = tmp_path / "passes.json"
    passes.write_text(json.dumps({"lakes": {}}), encoding="utf-8")
    run_pipeline.main(["lakes-fetch", "--passes", str(passes), "--out", str(tmp_path), "--max-new-lakes", "12"])
    assert seen["max_new_lakes"] == 12
    run_pipeline.main(["lakes-fetch", "--passes", str(passes), "--out", str(tmp_path)])
    assert seen["max_new_lakes"] is None


def test_published_lakes_are_never_held_back(tmp_path, capsys):
    """A lake already on the site that has no cached window (the cache was lost) is fetched in full whatever the cap:
    the cap only holds back lakes new to the register, so a lost cache never empties a published lake."""
    from sartale.remote import cache_path

    lakes = [_lake(f"n{i:02d}") for i in range(15)]
    published = {f"n{i:02d}" for i in range(0, 15, 2)}  # 8 of the 15, none cached
    doc = {lk.id: {"156A": [_row("2026-07-01")]} for lk in lakes}
    written = []

    def fake_fetch(lake, passes, out, session, stats):
        paths = [cache_path(out, lake.id, p) for p in passes]
        written.extend(paths)
        return paths

    run_pipeline.fetch_all(lakes, doc, tmp_path, session=None, fetch=fake_fetch, max_new_lakes=2,
                           published=published)
    fetched = {p.parent.name for p in written}
    assert fetched == published | {"n01", "n03"}  # every published lake, then the first 2 unpublished ones
    out = capsys.readouterr().out
    assert "5 new lakes wait for the next run (at most 2 new lakes per run): n05, n07, n09, n11, n13" in out
    assert "8 published lakes had no cached window and were fetched in full" in out


def test_lakes_fetch_cli_reads_the_published_lakes(tmp_path, monkeypatch):
    import json
    seen = {}
    monkeypatch.setattr(run_pipeline, "fetch_all", lambda lakes, doc, out, session, **kw: seen.update(kw) or [])
    monkeypatch.setattr(run_pipeline, "load_lakes", lambda p: [])
    passes = tmp_path / "passes.json"
    passes.write_text(json.dumps({"lakes": {}}), encoding="utf-8")
    site = tmp_path / "lakes.json"
    site.write_text(json.dumps({"lakes": [{"id": "attabad"}, {"id": "passu"}]}), encoding="utf-8")
    run_pipeline.main(["lakes-fetch", "--passes", str(passes), "--out", str(tmp_path), "--published", str(site)])
    assert seen["published"] == {"attabad", "passu"}
    run_pipeline.main(["lakes-fetch", "--passes", str(passes), "--out", str(tmp_path),
                       "--published", str(tmp_path / "none.json")])
    assert seen["published"] == set(), "no published lakes.json (a first build): nothing is published"
