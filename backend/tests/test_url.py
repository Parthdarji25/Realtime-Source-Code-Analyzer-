import pytest

from app.ingestion import URL_HELP, validate_repo_url


@pytest.mark.parametrize(
    ("url", "owner", "name"),
    [
        ("https://github.com/pallets/flask", "pallets", "flask"),
        ("https://github.com/pallets/flask/", "pallets", "flask"),
        ("https://github.com/pallets/flask.git", "pallets", "flask"),
        ("https://github.com/pallets/flask.git/", "pallets", "flask"),
        ("  https://github.com/pallets/flask\n", "pallets", "flask"),
        ("https://github.com/a-b/c.d_e-f", "a-b", "c.d_e-f"),
        ("https://github.com/a/.github", "a", ".github"),
    ],
)
def test_url_accepted(url, owner, name):
    ref = validate_repo_url(url)
    assert (ref.owner, ref.name) == (owner, name)
    assert ref.url == f"https://github.com/{owner}/{name}"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "flask",
        "http://github.com/a/b",
        "git://github.com/a/b",
        "ssh://git@github.com/a/b",
        "git@github.com:a/b.git",
        "file:///C:/Windows",
        "C:\\Users\\me\\repo",
        "/etc/passwd",
        "ext::sh -c whoami",
        "--upload-pack=calc",
        "https://gitlab.com/a/b",
        "https://github.com.evil.com/a/b",
        "https://evil.com/github.com/a/b",
        "https://api.github.com/a/b",
        "https://localhost/a/b",
        "https://127.0.0.1/a/b",
        "https://user:token@github.com/a/b",
        "https://github.com@evil.com/a/b",
        "https://github.com:8443/a/b",
        "https://github.com/a",
        "https://github.com/a/b/tree/main",
        "https://github.com/a//b",
        "https://github.com/a/..",
        "https://github.com/a/.git",
        "https://github.com/a/b.git.git",
        "https://github.com/../b",
        "https://github.com/-a/b",
        "https://github.com/a/b?x=1",
        "https://github.com/a/b#readme",
        "https://github.com/a/b%2e%2e",
        "https://github.com/a/b\nhttps://evil.com",
        "https://github.com/a/b c",
        "https://github.com/ａ/b",
    ],
)
def test_url_rejected(url):
    with pytest.raises(ValueError) as error:
        validate_repo_url(url)
    assert str(error.value) == URL_HELP


def test_repo_id_ignores_case_and_differs_between_repos():
    first = validate_repo_url("https://github.com/Pallets/Flask").repo_id
    assert first == validate_repo_url("https://github.com/pallets/flask.git").repo_id
    assert first != validate_repo_url("https://github.com/pallets/click").repo_id
