"""Contract tests for secret environment isolation."""

from __future__ import annotations

import os

from core.secret_env import is_secret_env_name, scrubbed_environment, secret_env_names_in


class TestIsSecretEnvName:
    """BDD: credential-shaped names are secret-bearing, ordinary ones are not."""

    def test_known_provider_keys_are_secret(self):
        for name in (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "AWS_SECRET_ACCESS_KEY",
            "GITHUB_TOKEN",
            "HF_TOKEN",
            "REPLICATE_API_TOKEN",
            "MISTRAL_API_KEY",
            "DATABASE_URL",
            "REDIS_URL",
        ):
            assert is_secret_env_name(name), name

    def test_suffix_heuristic_catches_project_secrets(self):
        for name in ("GROQ_API_KEY", "DEEPSEEK_TOKEN", "MY_SECRET", "DB_PASSWORD", "C2_PASSWD", "PG_DSN"):
            assert is_secret_env_name(name), name

    def test_ordinary_names_are_not_secret(self):
        for name in ("PATH", "HOME", "TERM", "PS1", "MONKEY", "LAZYOWN_AUTONOMOUS", ""):
            assert not is_secret_env_name(name), name

    def test_case_insensitive(self):
        assert is_secret_env_name("openai_api_key")


class TestSecretEnvNamesIn:
    """BDD: the audit helper lists exactly the secret names present."""

    def test_mapping_input(self):
        env = {"PATH": "/bin", "OPENAI_API_KEY": "x", "AWS_SECRET_ACCESS_KEY": "y"}
        assert secret_env_names_in(env) == ["AWS_SECRET_ACCESS_KEY", "OPENAI_API_KEY"]

    def test_os_environ_style_entries(self):
        entries = ["PATH=/bin", "GROQ_API_KEY=z", "malformed", "HOME=/root"]
        assert secret_env_names_in(entries) == ["GROQ_API_KEY"]

    def test_empty_environment(self):
        assert secret_env_names_in({}) == []


class TestScrubbedEnvironment:
    """BDD: the child environment keeps what tools need and drops secrets."""

    def test_secrets_removed_ordinary_kept(self):
        env = {"PATH": "/bin", "HOME": "/root", "OPENAI_API_KEY": "x", "VAULT_PASSWORD": "y"}
        scrubbed = scrubbed_environment(env)
        assert "OPENAI_API_KEY" not in scrubbed
        assert "VAULT_PASSWORD" not in scrubbed
        assert scrubbed["PATH"] == "/bin"
        assert scrubbed["HOME"] == "/root"

    def test_keep_list_preserves_explicit_names(self):
        env = {"AWS_ACCESS_KEY_ID": "id", "AWS_SECRET_ACCESS_KEY": "secret", "PATH": "/bin"}
        scrubbed = scrubbed_environment(env, keep=["aws_access_key_id"])
        assert scrubbed["AWS_ACCESS_KEY_ID"] == "id"
        assert "AWS_SECRET_ACCESS_KEY" not in scrubbed

    def test_source_is_not_mutated(self):
        env = {"OPENAI_API_KEY": "x", "PATH": "/bin"}
        before = dict(env)
        scrubbed_environment(env)
        assert env == before

    def test_defaults_to_process_environment(self, monkeypatch):
        monkeypatch.setenv("LAZY_TEST_API_KEY", "leak-me")
        monkeypatch.setenv("LAZY_TEST_PLAIN", "keep-me")
        scrubbed = scrubbed_environment()
        assert "LAZY_TEST_API_KEY" not in scrubbed
        assert scrubbed["LAZY_TEST_PLAIN"] == "keep-me"
        assert "PATH" in scrubbed or os.environ.get("PATH")
