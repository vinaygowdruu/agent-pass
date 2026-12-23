import sim.catalog
from agent_pass import setup


def test_first_start(world, tmp_path, monkeypatch, capsys):
    env = tmp_path / ".env"
    setup.make_env(env)
    text = env.read_text()
    setup.make_env(env)
    assert env.read_text() == text and "nothing was changed" in capsys.readouterr().out
    values = dict(line.split("=", 1) for line in text.splitlines() if not line.startswith("#"))
    assert len(set(values.values())) == len(values)
    for k, v in values.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATABASE_ADMIN_URL", world.admin_url)
    monkeypatch.setattr(setup.db, "create", lambda *_: None)  # the roles are shared by all test databases
    setup.prepare()
    setup.prepare()
    assert len(world.rows("select * from agents")) == 2


def test_the_billers_here_and_outside_are_the_same():
    assert {b.id: b.name for b in sim.catalog.BILLERS} == setup.BILLERS
