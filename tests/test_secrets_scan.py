from reviewbot.secrets_scan import scan_text

# Fake keys are assembled at runtime so this file itself never contains a key-shaped string.
GROQ = "gsk" + "_" + "A1b2C3d4" * 6
GOOGLE = "AQ" + "." + "Ab8RN6JULfakefakefake" * 3
PEM = "-----BEGIN " + "RSA PRIVATE KEY-----"


def kinds(path: str, text: str) -> set[str]:
    return {h.kind for h in scan_text(path, text)}


def test_detects_keys_anywhere() -> None:
    assert kinds("app/config.py", f'KEY = "{GROQ}"') == {"Groq API key"}
    assert "Google API key (AQ. format)" in kinds("README.md", GOOGLE)
    assert kinds("deploy/key.pem", PEM) == {"Private key"}


def test_filled_env_value_flagged_only_in_env_files() -> None:
    assert "Filled secret in env file" in kinds(".env.example", "GITHUB_TOKEN=abcdefabcdef123")
    assert kinds("settings.py", "GITHUB_TOKEN=abcdefabcdef123") == set()


def test_empty_values_are_fine() -> None:
    # Regression: an empty "TOKEN=" used to take the next line as its value.
    text = "GITHUB_TOKEN=\nGITHUB_APP_ID=\nGITHUB_WEBHOOK_SECRET=\n"
    assert kinds(".env.example", text) == set()


def test_allow_comment() -> None:
    assert kinds("t.py", f'k = "{GROQ}"  # secret-scan: allow') == set()


def test_hit_reports_line_not_secret() -> None:
    [hit] = scan_text("a.py", f"x = 1\ny = '{GROQ}'\n")
    assert hit.line == 2
    assert GROQ not in repr(hit)
