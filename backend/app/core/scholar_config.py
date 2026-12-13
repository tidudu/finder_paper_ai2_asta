from pydantic import EmailStr, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ScholarSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    SCHOLAR_HTTP_TIMEOUT: float = Field(default=30.0, gt=0)
    SCHOLAR_PAPER_FINDER_CONCURRENCY: int = Field(default=4, ge=1, le=100)
    SCHOLAR_PAPER_FINDER_SNIPPETS_ENABLED: bool = True
    SCHOLAR_CONTACT_EMAIL: EmailStr | None = None
    OPENALEX_BASE_URL: str = "https://api.openalex.org"
    OPENALEX_API_KEY: SecretStr | None = None
    SEMANTIC_SCHOLAR_BASE_URL: str = "https://api.semanticscholar.org/graph/v1"
    SEMANTIC_SCHOLAR_API_KEY: SecretStr | None = None
    ARXIV_BASE_URL: str = "https://export.arxiv.org/api"
    CROSSREF_BASE_URL: str = "https://api.crossref.org"
