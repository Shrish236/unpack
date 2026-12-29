"""An agent that is kept in one repository and works in another: where the session belongs, whose rules count, and what is sent."""

from __future__ import annotations

import gzip
import json
import shutil
import subprocess

import pytest

from cli import main as cli_main
from cli import paths
from cli.kiro.where import locate
from cli.store import Store
from tests.kiro_log import Log
from tests.laptop import home  # noqa: F401
from tests.two_repos import RULES, TEAM, agent, both, git_repo, personal, run, work, write


def rules(body: dict) -> dict[str, str]:
    """The files whose rules were broken, and whether the agent had them."""
    return {f["data"]["rule"]["path"]: f["data"]["loaded"] for f in body["findings"] if f["type"] == "rule_broken"}


def files(body: dict) -> dict[str, dict]:
    return {g["path"]: g for g in body["guidance"] or []}


@pytest.fixture
def two(home):  # noqa: F811
    return both(home)


def test_only_the_agents_folder_was_opened(home, two) -> None:  # noqa: F811
    hub, shop = two
    body, row = run(home, write(home, [hub], work(shop)))
    assert (body["repo"]["name"], body["agent_repo"], row["repo"]) == ("shop", "acme/agent-hub", "acme/shop")
    [other] = body["others"]
    assert (other["name"], other["opened"], other["changed"]) == ("agent-hub", True, 0)
    assert body["summary"]["files_changed"] == ["gen/g.py", "legacy/l.py", "src/a.py"], "told from the repository where the work happened"
    assert rules(body) == {TEAM: "loaded", RULES: "not_opened"}
    assert files(body)[TEAM]["given_by"] == "fixer" and files(body)[TEAM]["repo"] == "acme/agent-hub"
    [never] = [f for f in body["findings"] if f["data"].get("loaded") == "not_opened"]
    assert "never got" in never["title"]


def test_a_personal_agent_that_names_files_of_another_repository(home, two) -> None:  # noqa: F811
    hub, shop = two
    personal(home, hub)
    (hub / ".kiro/steering/unused.md").write_text("Never edit files in `src/`.\n")
    body, _ = run(home, write(home, [shop], work(shop)))
    assert (body["repo"]["name"], body["agent_repo"]) == ("shop", "acme/agent-hub")
    assert rules(body) == {TEAM: "loaded", RULES: "unknown"}
    assert "acme/agent-hub:.kiro/steering/unused.md" not in files(body), "the agent does not list it, so it never had it"


def test_a_personal_agent_that_is_a_link_into_its_repository(home, two) -> None:  # noqa: F811
    hub, shop = two
    (home / ".kiro/agents").mkdir(parents=True)
    (home / ".kiro/agents/fixer.json").symlink_to(hub / ".kiro/agents/fixer.json")
    assert run(home, write(home, [shop], work(shop)))[0]["agent_repo"] == "acme/agent-hub"


@pytest.mark.parametrize("order", [0, 1])
def test_both_folders_opened(home, two, order) -> None:  # noqa: F811
    hub, shop = two
    body, _ = run(home, write(home, [hub, shop][:: -1 if order else 1], work(shop)))
    assert (body["repo"]["name"], body["agent_repo"]) == ("shop", "acme/agent-hub")
    assert rules(body) == {TEAM: "loaded", RULES: "unknown"}, "each rule was checked against the files of the shop"


def test_the_folder_above_both_was_opened(home, two) -> None:  # noqa: F811
    _, shop = two
    (home / "all").mkdir()
    shop = shop.rename(home / "all/shop")
    body, _ = run(home, write(home, [home / "all"], work(shop)))
    assert body["repo"]["name"] == "shop" and RULES in rules(body)


def test_a_workflow_that_was_started_elsewhere(home, two) -> None:  # noqa: F811
    hub, shop = two
    write(home, [hub], Log().user("Run the flow").say("ok").end(), sid="sess_own")
    body, _ = run(home, write(home, [shop], work(shop), parentSessionId="sess_own"))
    assert (body["repo"]["name"], body["agent_repo"]) == ("shop", "acme/agent-hub")
    assert rules(body)[TEAM] == "unknown", "the starter had the file, but nobody knows whether this step did"
    assert files(body)[TEAM].get("given_by") is None


def test_work_in_the_agents_own_repository_names_no_other(home, two) -> None:  # noqa: F811
    hub, _ = two
    body, row = run(home, write(home, [hub], Log().user("Tidy").edit(f"{hub}/Makefile", "a", "b").say("Done.").end(), agentMode="fixer"))
    assert (body["repo"]["name"], body["agent_repo"], row["also"]) == ("agent-hub", "acme/agent-hub", "") and "others" not in body


def test_files_changed_in_several_repositories(home, two) -> None:  # noqa: F811
    hub, shop = two
    log = work(shop).user("And the hub").tool("str_replace", {"path": f"{hub}/Makefile", "oldStr": "a", "newStr": "b"}).say("Done.").end()
    body, row = run(home, write(home, [hub], log))
    assert body["repo"]["name"] == "shop", "the one with the most changes"
    assert [(o["name"], o["changed"]) for o in body["others"]] == [("agent-hub", 1)] and row["also"] == " acme/agent-hub "
    assert "acme/agent-hub:Makefile" in body["summary"]["files_changed"]


def test_one_look_into_another_repository_moves_nothing(home, two) -> None:  # noqa: F811
    hub, shop = two
    body, _ = run(home, write(home, [shop], Log().user("How do they do it?").sh(f"cat {hub}/Makefile", "x").say("So.").end()))
    assert body["repo"]["name"] == "shop" and "others" not in body


def test_only_looking_counts_where_most_of_it_happened(home, two) -> None:  # noqa: F811
    hub, shop = two
    log = Log().user("Explain").sh(f"cat {shop}/src/a.py", "1").sh(f"git -C {shop} log", "x").say("So.").end()
    assert run(home, write(home, [hub], log))[0]["repo"]["name"] == "shop"


def test_a_worktree_of_the_other_repository_is_that_repository(home, two) -> None:  # noqa: F811
    hub, shop = two
    subprocess.run(["git", "worktree", "add", "-q", str(home / "wt"), "-b", "x"], cwd=shop, check=True)
    body, _ = run(home, write(home, [hub], work(home / "wt")))
    assert body["repo"]["name"] == "shop" and RULES in rules(body)
    assert body["summary"]["files_changed"] == ["gen/g.py", "legacy/l.py", "src/a.py"]


# What people chose counts for every repository that a session holds text of


@pytest.mark.parametrize("which", ["agent-hub", "shop"])
def test_a_repository_that_opted_out(home, two, which) -> None:  # noqa: F811
    hub, shop = two
    folder = write(home, [hub], work(shop))
    body, row = run(home, folder, {"excluded_repos": [f"acme/{which}"]})
    assert body is None and row["why"] == "repository opted out"


@pytest.mark.parametrize("which", [0, 1])
def test_a_repository_that_turned_unpack_off(home, two, which) -> None:  # noqa: F811
    (two[which] / ".unpack.yml").write_text("capture: off\n")
    body, row = run(home, write(home, [two[0]], work(two[1])))
    assert body is None and row["why"] == "repository opted out"


@pytest.mark.parametrize("which", [0, 1])
def test_a_repository_that_sends_no_text(home, two, which) -> None:  # noqa: F811
    (two[which] / ".unpack.yml").write_text("capture: metadata\n")
    body, _ = run(home, write(home, [two[0]], work(two[1])))
    assert body["capture_mode"] == "metadata" and "agent_repo" not in body and "legacy" not in json.dumps(body)


def test_an_agents_home_that_stays_out_is_not_mentioned(home, two) -> None:  # noqa: F811
    hub, shop = two
    personal(home, hub)
    body, _ = run(home, write(home, [shop], work(shop)), {"excluded_repos": ["acme/agent-hub"]})
    assert body["repo"]["name"] == "shop" and "agent_repo" not in body and "others" not in body
    assert "agent-hub" not in json.dumps(files(body))


def test_keys_of_every_repository_are_taken_out(home, two) -> None:  # noqa: F811
    hub, shop = two
    for root, key in ((hub, "blue-kettle-mountain-77"), (shop, "green-table-river-42")):
        (root / ".env").write_text(f"ODD_VALUE={key}\n")
    log = work(shop).user("Show both").say("They are blue-kettle-mountain-77 and green-table-river-42.").end()
    text = json.dumps(run(home, write(home, [hub], log))[0])
    assert "blue-kettle" not in text and "green-table" not in text


def test_the_folder_filter_and_ignoring_reach_both(home, two, capsys) -> None:  # noqa: F811
    hub, shop = two
    folder = write(home, [hub], work(shop))
    from cli.runner import Runner
    for name, wanted in (("acme/shop", True), ("acme/agent-hub", True), ("acme/other", False)):
        runner = Runner(Store(), server="http://localhost:1", settings={"ai": False}, kiro_dir=home / "kiro")
        runner.focus = name
        assert runner._in_focus(folder, 1) is wanted
    paths.save_config(server="http://localhost:1")
    run(home, folder)
    assert Store().rows("SELECT 1 FROM uploads")
    cli_main.main(["ignore", "acme/agent-hub"])
    assert not Store().rows("SELECT 1 FROM uploads"), "what waits holds text of the ignored repository too"


# The rules as they were


def test_rules_of_both_repositories_are_kept_while_a_session_is_open(home, two) -> None:  # noqa: F811
    hub, shop = two
    folder = write(home, [hub], work(shop))
    run(home, folder)
    shutil.rmtree(hub / ".kiro")
    more = work(shop).user("Go on").say("Yes.").end()
    body, _ = run(home, write(home, [hub], more))
    assert rules(body) == {TEAM: "loaded", RULES: "not_opened"}, "a file that was deleted since was still there for the agent"


def test_a_note_of_an_older_version_is_still_read(home, two) -> None:  # noqa: F811
    hub, shop = two
    folder = write(home, [hub], work(shop))
    run(home, folder)
    store = Store()
    [row] = store.rows("SELECT snapshot FROM sessions")
    kept = json.loads(gzip.decompress(row["snapshot"]))
    old = kept["also"]["acme/agent-hub"] | {"agents_seen": ["fixer"]}  # what 0.3.17 kept: the opened folder, without a name
    with store.tx() as db:
        db.execute("UPDATE sessions SET snapshot = ?", (gzip.compress(json.dumps(old).encode()),))
    shutil.rmtree(hub / ".kiro")
    body, _ = run(home, write(home, [hub], work(shop).user("Go on").say("Yes.").end()))
    assert rules(body)[TEAM] == "loaded"


def test_a_store_of_an_older_version_gets_the_new_column(home) -> None:  # noqa: F811
    store = Store()
    store.save_session("sess_old", dir="/x", size=1, mtime=1, state="sent", repo="acme/shop")
    with store.tx() as db:
        db.execute("ALTER TABLE sessions DROP COLUMN also")
    assert Store().rows("SELECT repo, also FROM sessions")[0]["also"] == ""


def test_an_agent_that_exists_nowhere(home, two) -> None:  # noqa: F811
    _, shop = two
    body, _ = run(home, write(home, [shop], work(shop, "nobody")))
    assert body["repo"]["name"] == "shop" and "agent_repo" not in body and rules(body) == {RULES: "unknown"}


def test_the_home_folder_in_git_is_no_project(home, two) -> None:  # noqa: F811
    _, shop = two
    subprocess.run(["git", "init", "-q"], cwd=home, check=True)
    (home / "notes").mkdir()
    where = locate([str(shop)], {}, work(shop).tool("str_replace", {"path": f"{home}/notes/a.md", "oldStr": "1", "newStr": "2"}).lines, {})
    assert where.name == "acme/shop" and where.others == ()


def test_relative_paths_of_a_personal_agent_start_from_the_opened_folder(home, two) -> None:  # noqa: F811
    _, shop = two
    (home / ".kiro/agents").mkdir(parents=True)
    (home / ".kiro/agents/fixer.json").write_text(json.dumps({"name": "fixer", "resources": ["file://../agent-hub/.kiro/steering/team.md", f"file://{RULES}"]}))
    body, _ = run(home, write(home, [shop], work(shop)))
    assert body["agent_repo"] == "acme/agent-hub"
    assert rules(body) == {TEAM: "loaded", RULES: "loaded"}


def test_names_of_agents_in_subfolders(home) -> None:  # noqa: F811
    from unpack_core.snapshot import agent_files

    root = git_repo(home / "agent-hub", {".kiro/agents/team/planner.json": "{}", ".kiro/agents/team/other.json": '{"name": "named"}', ".kiro/agents/x.json": agent()})
    assert set(agent_files(root / ".kiro")) == {"team/planner", "named", "fixer"}


def test_a_repository_inside_another_is_told_apart(home, two) -> None:  # noqa: F811
    hub, shop = two
    inner = git_repo(shop / "vendor/lib", {"a.py": "1\n"})
    log = work(shop).user("And the library").tool("str_replace", {"path": f"{inner}/a.py", "oldStr": "1", "newStr": "2"}).say("Done.").end()
    body, _ = run(home, write(home, [hub], log))
    assert body["repo"]["name"] == "shop" and "acme/lib:a.py" in body["summary"]["files_changed"]


def test_long_path_in_a_log_does_not_crash(home, two) -> None:  # noqa: F811
    _, shop = two
    log = Log().user("Look at /" + "a" * 300 + "/file.txt").say("Done.").end()
    where = locate([str(shop)], {}, log.lines, {})
    assert where.name == "acme/shop" and where.others == ()
