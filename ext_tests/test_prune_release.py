"""The rolling release loses the assets a build no longer produces, and never more."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

from ext_tests import ROOT

_spec = importlib.util.spec_from_file_location("prune_release", ROOT / "scripts" / "prune_release.py")
assert _spec and _spec.loader
pr = importlib.util.module_from_spec(_spec)
sys.modules["prune_release"] = pr
_spec.loader.exec_module(pr)


class FakeGh:
    """The few ``gh`` commands the script uses, over a list of asset names."""

    def __init__(self, assets: list[str], refuse: tuple[str, ...] = ()) -> None:
        self.assets, self.refuse, self.calls = list(assets), refuse, []

    def __call__(self, cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        if cmd[1:3] == ["release", "view"]:
            return subprocess.CompletedProcess(cmd, 0, "\n".join(self.assets) + "\n", "")
        if cmd[1:3] == ["release", "delete-asset"]:
            name = cmd[4]
            if name in self.refuse:
                return subprocess.CompletedProcess(cmd, 1, "", "HTTP 500")
            self.assets.remove(name)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(cmd)


def built(tmp_path: Path, *names: str) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in ("synth-repo.json", "synth-repo.json.sig", *names):
        (dist / name).write_text("x")
    return dist


def test_what_is_no_longer_built_is_removed_and_what_is_built_stays(tmp_path: Path) -> None:
    dist = built(tmp_path, "scarlet-raine-zen.zip", "scarlet-raine-zen--icon.png")
    gh = FakeGh(
        [
            "scarlet-raine-zen.zip",
            "scarlet-raine-zen--icon.png",
            "scarlet-raine-synth_stage.zip",  # moved to another repository
            "synth-repo.json",
            "synth-repo.json.sig",
            "scarlet-raine-skin_riko--Riko-preview.png",  # a screenshot that is gone
        ]
    )
    assert pr.main(["latest-develop", str(dist)], run=gh) == 0
    assert gh.assets == [
        "scarlet-raine-zen.zip",
        "scarlet-raine-zen--icon.png",
        "synth-repo.json",
        "synth-repo.json.sig",
    ]


def test_a_build_without_a_catalog_removes_nothing(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    gh = FakeGh(["scarlet-raine-zen.zip"])
    assert pr.main(["latest", str(dist)], run=gh) == 1
    assert gh.calls == [] and gh.assets == ["scarlet-raine-zen.zip"]  # not even listed


def test_a_dry_run_only_says_what_it_would_do(tmp_path: Path, capsys: Any) -> None:
    dist = built(tmp_path)
    gh = FakeGh(["old.zip", "synth-repo.json"])
    assert pr.main(["t", str(dist), "--dry-run"], run=gh) == 0
    assert gh.assets == ["old.zip", "synth-repo.json"]
    assert "would remove old.zip" in capsys.readouterr().out


def test_a_name_github_rewrites_is_not_taken_for_stale(tmp_path: Path) -> None:
    """GitHub turns anything but letters, digits and ``._-`` into a dot."""
    dist = built(tmp_path, "scarlet-raine-a b.zip")
    gh = FakeGh(["scarlet-raine-a.b.zip", "synth-repo.json"])
    assert pr.main(["t", str(dist)], run=gh) == 0
    assert gh.assets == ["scarlet-raine-a.b.zip", "synth-repo.json"]


def test_one_that_cannot_be_removed_does_not_stop_the_others_but_fails_the_run(
    tmp_path: Path,
) -> None:
    dist = built(tmp_path)
    gh = FakeGh(["a.zip", "b.zip", "synth-repo.json"], refuse=("a.zip",))
    assert pr.main(["t", str(dist)], run=gh) == 1
    assert gh.assets == ["a.zip", "synth-repo.json"]  # b went anyway


def test_the_workflow_uses_the_script_and_the_listing_failure_is_reported(
    tmp_path: Path,
) -> None:
    workflow = (ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    assert 'python scripts/prune_release.py "$TAG" dist' in workflow
    # it runs after the upload, so a failed upload never leaves a release without packages
    assert workflow.index("gh release upload") < workflow.index("prune_release.py")

    def failing(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, "", "no such release")

    assert pr.main(["t", str(built(tmp_path))], run=failing) == 1
