"""Settings from environment variables (and a local .env file).

Secrets are SecretStr: printing or logging the settings object shows '**********'.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    # The repo's .env first, then one in the current folder (which wins if both exist).
    model_config = SettingsConfigDict(env_file=(REPO_ROOT / ".env", ".env"),
                                      env_file_encoding="utf-8", extra="ignore")

    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None

    # "provider:model-id". Pinned exact IDs, never "latest" aliases.
    reviewbot_reviewer_model: str = "groq:openai/gpt-oss-120b"

    reviewbot_run_budget_inr: float = 50.0
    reviewbot_total_budget_inr: float = 500.0
    reviewbot_usd_inr_rate: float = 89.0

    # Provider rate limits used by the pacer (free tier values; raise them on paid tiers).
    reviewbot_groq_tpm: int | None = 8000
    reviewbot_groq_rpm: int | None = 30
    reviewbot_gemini_tpm: int | None = None
    reviewbot_gemini_rpm: int | None = None

    reviewbot_pricing_path: Path = REPO_ROOT / "config" / "pricing.toml"
    reviewbot_ledger_path: Path = REPO_ROOT / "runs" / "ledger.jsonl"

    # GitHub. A token (Action / local CLI) or App credentials (deployed server).
    github_token: SecretStr | None = None
    github_app_id: str | None = None
    # The App's private key: the PEM text itself (hosts like Render take env vars, not
    # files), or a path to the .pem file for local use. Never committed (*.pem is ignored).
    github_app_private_key: SecretStr | None = None
    github_app_private_key_path: Path | None = None
    github_webhook_secret: SecretStr | None = None
    # Comma-separated GitHub owners (users/orgs) whose PRs the App may review. Anyone can
    # install a public App; without this list strangers could spend our LLM quota.
    reviewbot_allowed_owners: str = ""
    reviewbot_review_drafts: bool = False

    @field_validator("groq_api_key", "gemini_api_key", "github_token",
                     "github_app_private_key", "github_webhook_secret", mode="before")
    @classmethod
    def _empty_is_unset(cls, v: object) -> object:
        """An empty env var means "not set". A GitHub Action passes an empty string for a
        secret that doesn't exist; treating it as a key gave 2 minutes of retried
        "network errors" instead of one clear message."""
        return None if isinstance(v, str) and not v.strip() else v

    def allowed_owners(self) -> set[str]:
        return {o.strip().lower() for o in self.reviewbot_allowed_owners.split(",")
                if o.strip()}

    def app_private_key(self) -> str | None:
        if self.github_app_private_key is not None:
            return self.github_app_private_key.get_secret_value().replace("\\n", "\n")
        if self.github_app_private_key_path is not None:
            return self.github_app_private_key_path.read_text(encoding="utf-8")
        return None


class ReviewConfig(BaseModel):
    """Knobs of the review itself. Recorded in every result so runs are reproducible."""

    # "multi": understand + 4 specialist passes per unit (the product).
    # "single": one prompt per unit covering every category (the ablation baseline).
    mode: Literal["multi", "single"] = "multi"

    unit_token_budget: int = 3000
    context_lines: int = 5
    understand_token_budget: int = 6000
    confidence_threshold: float = 0.6
    max_comments: int = 15
    max_concurrency: int = 4
    understand_max_output_tokens: int = 1500
    specialist_max_output_tokens: int = 3000
    # Reliability
    max_units: int = 40  # beyond this, units are listed as NOT reviewed (cost guard)
    call_timeout_s: float = 90.0  # per HTTP attempt
    run_deadline_s: float = 900.0  # passes not started by then are listed as NOT reviewed
    max_reasks: int = 1
    max_attempts: int = 4  # per ask, including the first
