"""What someone else deploys: the settings, and updating a copy."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("update", HERE / "scripts" / "update.py")
update = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(update)

SHARED = update.read_jsonc(HERE / "wrangler.jsonc")
OWN = HERE / "wrangler.agenticpossible.jsonc"  # one site's settings, which others don't have


@pytest.mark.skipif(not OWN.exists(), reason="a copy has its own settings")
def test_shared_settings_belong_to_nobody():
    text = (HERE / "wrangler.jsonc").read_text()
    assert "agenticpossible" not in text and "routes" not in SHARED and "ACCESS_AUD" not in SHARED["vars"]
    assert set(SHARED["d1_databases"][0]["database_id"]) == {"0", "-"}
    assert SHARED["workers_dev"] is True and SHARED["preview_urls"] is False


@pytest.mark.skipif(not OWN.exists(), reason="only in the original repository")
def test_the_two_settings_files_agree():
    own = update.read_jsonc(OWN)
    for key in ("main", "compatibility_date", "compatibility_flags", "limits", "triggers"):
        assert own[key] == SHARED[key]
    its_own = dict.fromkeys(["ACCESS_AUD", "LIMITS", "CONTACT_EMAIL", "SITE_HOST", "STRIPE_PRICE_MONTH", "STRIPE_PRICE_YEAR", "STRIPE_MANAGED_PAYMENTS"])
    assert {**own["vars"], **its_own} == {**SHARED["vars"], **its_own} and own["vars"]["ACCESS_AUD"]
    for key in ("d1_databases", "workflows"):
        assert [b["binding"] for b in own[key]] == [b["binding"] for b in SHARED[key]]
    # Other names, so deploying the wrong file can't replace the live site.
    assert own["name"] != SHARED["name"] and own["workflows"][0]["name"] != SHARED["workflows"][0]["name"]


@pytest.mark.skipif(not OWN.exists(), reason="only in the original repository")
def test_the_login_and_the_reader_are_at_the_same_address():
    own, login = update.read_jsonc(OWN), update.read_jsonc(HERE.parent / "login" / OWN.name)
    assert own["routes"][0]["pattern"] == own["vars"]["SITE_HOST"]
    assert login["vars"]["BASE_URL"] == f"https://{own['vars']['SITE_HOST']}"


def test_the_button_asks_only_for_the_required_key_and_describes_it():
    lines = (HERE / ".dev.vars.example").read_text().splitlines()
    secrets = {line.split("=")[0] for line in lines if "=" in line and not line.startswith("#")}
    assert secrets == {"OPENROUTER_API_KEY"}  # the button's form refuses an empty field, so an optional key can't be here
    described = json.loads((HERE / "package.json").read_text())["cloudflare"]["bindings"]
    assert secrets | set(SHARED["vars"]) == set(described)


def test_comments_are_only_dropped_outside_strings(tmp_path):
    f = tmp_path / "x.jsonc"
    f.write_text('{ // one\n "a": "https://x.example/*,]", /* two\n */ "b": [1, 2,],\n}')
    assert update.read_jsonc(f) == {"a": "https://x.example/*,]", "b": [1, 2]}


def repo(path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t.example", "commit", "-qm", "x", "--no-gpg-sign"]):
        subprocess.run(["git", *args], cwd=path, check=True)
    return path


@pytest.mark.parametrize("folder", ["", "app/reader/"])
def test_an_update_replaces_the_code_and_keeps_what_is_yours(tmp_path, folder):
    mine = {"name": "my-reader", "main": "src/entry.py", "vars": {"A": "mine"}, "d1_databases": [{"binding": "DB", "database_id": "1"}]}
    latest = {"name": "reader", "main": "src/entry.py", "vars": {"A": "x", "B": "2"}, "d1_databases": [{"binding": "DB", "database_id": "0"}], "queues": {}}
    here = repo(tmp_path / "here", {"wrangler.jsonc": json.dumps(mine), "src/entry.py": "old", "src/gone.py": "", "src/mine.py": "keep"})
    new = repo(tmp_path / "new", {f"{folder}wrangler.jsonc": json.dumps(latest), f"{folder}wrangler.site.jsonc": "{}", f"{folder}src/entry.py": "new", f"{folder}src/gone.py": ""})
    (new / folder / "src/gone.py").unlink()
    repo(new, {f"{folder}migrations/0002_b.sql": "sql"})
    todo = update.update(here, new)
    assert (here / "src/entry.py").read_text() == "new" and (here / "migrations/0002_b.sql").exists()
    assert not (here / "src/gone.py").exists() and (here / "src/mine.py").read_text() == "keep"
    assert not (here / "wrangler.site.jsonc").exists()
    assert json.loads((here / "wrangler.jsonc").read_text()) == mine
    assert todo == ['"queues" is new: {}', '"vars" has a new entry: "B": "2"']


@pytest.mark.parametrize("files, says", [
    ({"src/main.py": ""}, "doesn't hold the reader"),
    ({"wrangler.jsonc": "{}", "src/entry.py": "new", ".dev.vars": "KEY=theirs"}, "doesn't track: .dev.vars"),
    ({"wrangler.jsonc": "{oops", "src/entry.py": "new"}, "can't be read"),
])
def test_an_update_that_cannot_work_changes_nothing(tmp_path, files, says):
    here = repo(tmp_path / "here", {"wrangler.jsonc": "{}", "src/entry.py": "old", ".gitignore": ".dev.vars"})
    (here / ".dev.vars").write_text("KEY=mine")
    with pytest.raises(SystemExit, match=says):
        update.update(here, repo(tmp_path / "other", files))
    assert (here / "src/entry.py").read_text() == "old" and (here / ".dev.vars").read_text() == "KEY=mine"


def test_a_copy_ignores_what_running_it_leaves_behind():
    ignored = (HERE / ".gitignore").read_text().split()  # the copy has only this one
    assert {".dev.vars", ".venv/", "__pycache__/", ".pytest_cache/", "node_modules/", ".wrangler/"} <= set(ignored)


@pytest.mark.skipif(not OWN.exists(), reason="only in the original repository")
def test_the_sites_own_limits_can_be_read(monkeypatch, capsys):
    from reader_core import limits

    monkeypatch.setattr(limits, "ALLOWED", dict(limits.ALLOWED))
    text = update.read_jsonc(OWN)["vars"]["LIMITS"]
    limits.use_setting(text)
    assert set(json.loads(text)) == set(limits.ALLOWED) and not capsys.readouterr().out
    assert limits.ALLOWED["tokens"].paid > limits.PAID_TOPICS * 13_000  # what a topic uses in a day
