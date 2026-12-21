

def test_harness_version_ignores_git_hook_repo_vars(monkeypatch, tmp_path):
    """push 훅 안에서는 git이 GIT_DIR로 팀 저장소를 가리킨다. 하네스 판은 그래도 하네스 저장소에서 읽어야 한다."""
    import subprocess
    from harness import paths
    expected = paths.harness_version()
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert paths.harness_version() == expected
