"""Exercise the Skill Manager SDK from the selected product's Python runtime."""
from importlib.metadata import version
import json
from pathlib import Path
import sys

from skill_manager import FileContent, Manager


def main():
    phase, home_arg, workspace_arg = sys.argv[1:]
    assert phase in {"before", "after", "repair"}
    expected = "0.1.0b0" if phase == "before" else "0.1.0b1"
    assert version("aixand-skill-manager") == expected
    if phase != "before":
        assert version("aixand-prompt-manager") == "0.1.0b1"

    workspace = Path(workspace_arg)
    manager = Manager(Path(home_arg))
    skill = manager.skill("qualification", "review")
    project_root = workspace / "qualification-project"
    project = manager.project(project_root)
    source = workspace / "qualification-sources" / "review"
    snapshot_path = workspace / "qualification-skill-snapshot.json"
    original = b"---\nname: review\ndescription: Review proposed changes.\n---\nCheck the changes.\n"
    custom = original.replace(b"Check the changes.", b"Check changes and test coverage.")
    reference = b"\x00\xff\x01"

    if phase == "before":
        (source / "assets").mkdir(parents=True)
        (source / "SKILL.md").write_bytes(original)
        (source / "assets/sample.bin").write_bytes(reference)
        first = skill.register(source, publisher_revision=1).content
        skill.save({"SKILL.md": FileContent(custom)}, expected_revision=first.revision)
        project_root.mkdir()
        plan = project.preview_connect([skill.reference], skills_dir="skills")
        assert project.connect(plan)["status"] == "completed"

    saved = skill.resolve()
    assert saved.status["customized"]
    assert saved.read_file("SKILL.md") == custom
    assert saved.read_file("assets/sample.bin") == reference
    history = skill.history()
    assert len(history) >= 2
    connections = project.connections()["connections"]
    assert len(connections) == 1 and connections[0]["status"] == "installed"
    assert connections[0]["digest"] == saved.digest and not connections[0]["update_available"]
    installed = project_root / "skills/review"
    assert (installed / "SKILL.md").read_bytes() == custom
    assert (installed / "assets/sample.bin").read_bytes() == reference
    snapshot = json.dumps({"revision": saved.revision, "digest": saved.digest,
                           "history": history, "connections": connections}, sort_keys=True)
    if phase == "before":
        snapshot_path.write_text(snapshot, encoding="utf-8")
    else:
        assert snapshot_path.read_text(encoding="utf-8") == snapshot

    new_skill = manager.skill("qualification", "after-update")
    added = b"---\nname: after-update\ndescription: Confirm the upgraded library can write.\n---\nSaved after upgrade.\n"
    if phase == "after":
        new_source = workspace / "qualification-sources" / "after-update"
        new_source.mkdir()
        (new_source / "SKILL.md").write_bytes(added)
        new_skill.register(new_source, publisher_revision=1)
    if phase != "before":
        assert new_skill.resolve().read_file("SKILL.md") == added


if __name__ == "__main__":
    main()
