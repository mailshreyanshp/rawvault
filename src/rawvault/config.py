"""Parse strict settings and independently configured feed definitions."""

import collections.abc
import ipaddress
import pathlib
import re
import types
import urllib.parse
from typing import Annotated, Literal, Self

import pydantic
import yaml

FeedPattern = Literal[
    "direct_file", "directory_index", "multi_step_download", "paginated_api"
]
StorageMode = Literal["local", "s3_compat"]
PositiveInt = Annotated[int, pydantic.Field(gt=0)]
PositiveFloat = Annotated[float, pydantic.Field(gt=0, allow_inf_nan=False)]
_FEED_ID = r"^[a-z][a-z0-9_]{1,48}$"
FeedId = Annotated[str, pydantic.Field(pattern=_FEED_ID)]

FEED_ID_PATTERN = re.compile(_FEED_ID)
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
_RESERVED_ENV_PREFIXES = (
    "AWS_",
    "B2_",
    "CLOUDFLARE_",
    "GH_",
    "HEALTHCHECKS_",
    "NTFY_",
    "OTS_",
    "PUSHOVER_",
    "PYTHON",
    "R2_",
    "RCLONE_",
    "TELEGRAM_",
    "RAWVAULT_",
    "VAULT_",
)
_RESERVED_ENV_NAMES = frozenset(
    {"GITHUB_TOKEN", "HOME", "PATH", "SYSTEMROOT", "TEMP", "TMP", "USERPROFILE"}
)


class ConfigError(ValueError):
    """Identify an invalid settings file or feed declaration."""


def public_hostname(host: str) -> bool:
    """Check a configured provenance hostname without performing DNS I/O."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return bool(
            _HOST.fullmatch(host)
            and "." in host
            and ".." not in host
            and not re.fullmatch(r"[0-9.]+", host)
            and not host.endswith((".localhost", ".local", ".internal"))
        )
    return address.is_global and not address.is_multicast


def provenance_host(url: str) -> str:
    """Validate a public HTTPS URL without credentials or fragments."""
    try:
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ""
        if (
            parsed.scheme == "https"
            and parsed.netloc == host
            and public_hostname(host)
            and "#" not in url
            and "\\" not in url
            and not any(char.isspace() or ord(char) < 32 for char in url)
        ):
            return host
    except ValueError:
        pass
    raise ConfigError("Provenance URL requires a public HTTPS hostname")


class ProbePolicy(pydantic.BaseModel):
    """Define the interval bounds and informational age for archive probes."""

    min_probe_interval_hours: PositiveInt = 6
    max_probe_interval_hours: PositiveInt = 24
    probe_backoff_factor: Annotated[
        float, pydantic.Field(ge=1.0, allow_inf_nan=False)
    ] = 1.5
    backstop_full_fetch_hours: PositiveInt | None = None
    change_warn_hours: PositiveInt = 72

    @pydantic.model_validator(mode="after")
    def validate_probe_policy(self) -> Self:
        """Keep the quiet ceiling at or above the politeness floor."""
        if self.max_probe_interval_hours < self.min_probe_interval_hours:
            raise ValueError("maximum probe interval is below the minimum")
        return self


class Settings(ProbePolicy):
    """Store immutable core settings shared across feeds and workers."""

    model_config = pydantic.ConfigDict(
        strict=True, frozen=True, extra="forbid", validate_default=True
    )

    data_dir: str = "data"
    storage_mode: StorageMode = "local"
    concurrency: PositiveInt = 1
    chunk_size: PositiveInt = 1_048_576
    connect_timeout: PositiveFloat = 10.0
    read_timeout: PositiveFloat = 60.0
    worker_timeout: PositiveFloat = 1800.0
    min_free_bytes: Annotated[int, pydantic.Field(ge=0)] = 536_870_912
    max_metadata_bytes: PositiveInt = 16_777_216
    min_bytes: PositiveInt = 1
    max_bytes: PositiveInt = 1_073_741_824
    max_redirects: Annotated[int, pydantic.Field(ge=0)] = 5
    max_attempts: PositiveInt = 4
    max_retry_after: PositiveFloat = 120.0
    rate_per_second: PositiveFloat = 1.0
    user_agent: str = "rawvault/0.1 (public-record archival crawler)"
    zip_member_cap: PositiveInt = 10_000
    zip_ratio_cap: PositiveFloat = 200.0
    max_expanded_bytes: PositiveInt = 17_179_869_184
    anomaly_min_ratio: Annotated[float, pydantic.Field(gt=0, le=1)] = 0.35
    anomaly_min_samples: PositiveInt = 3
    status_size_swing_pct: PositiveFloat = 20.0
    staging_retention_hours: PositiveInt = 24
    quarantine_retention_hours: PositiveInt = 720

    @pydantic.model_validator(mode="after")
    def validate_settings(self) -> Self:
        """Check settings with relationships or path restrictions."""
        path = pathlib.PureWindowsPath(self.data_dir)
        if not self.data_dir or path.anchor or ".." in path.parts:
            raise ValueError("data_dir must stay within the project root")
        if self.min_bytes > self.max_bytes:
            raise ValueError("min_bytes must be no larger than max_bytes")
        if not self.user_agent.strip() or "\n" in self.user_agent:
            raise ValueError("user_agent must be a single nonempty line")
        return self


class FeedConfig(ProbePolicy):
    """Describe one adapter's allowed inputs, schedule and provenance."""

    model_config = pydantic.ConfigDict(
        strict=True, frozen=True, extra="forbid", validate_default=True
    )

    feed_id: FeedId
    pattern: FeedPattern
    tier: Literal["lightweight", "heavy"] = pydantic.Field(
        default="lightweight",
        validation_alias=pydantic.AliasChoices("tier", "group"),
    )
    tags: tuple[str, ...] = ()
    enabled: bool = True
    enabled_with_env: str | None = None
    profiles: tuple[str, ...] = ()
    discovery_url: str
    allowed_hosts: tuple[str, ...] = ()
    allowed_host_suffixes: tuple[str, ...] = ()
    respect_robots: bool = True
    allow_unavailable_robots: bool = False
    api_authorized: str = ""
    min_bytes: PositiveInt | None = None
    max_bytes: PositiveInt | None = None
    worker_timeout: PositiveFloat | None = None
    probe_head: bool = False
    rate_per_second: PositiveFloat | None = None
    rate_limit_env_var: str | None = None
    keyed_rate_per_second: PositiveFloat | None = None
    allow_keyless_fallback: bool = False
    license: Annotated[str, pydantic.Field(min_length=1)]
    license_id: str | None = None
    license_urls: tuple[str, ...] = ()
    license_allowed_hosts: tuple[str, ...] = ()
    attribution_text: str = ""
    restricted_fields_note: str = ""
    license_review_required: bool = False
    pii_classification: str = "unspecified"
    caveats: tuple[str, ...] = ()
    primary_keys: tuple[str, ...] = ()
    required_env_vars: tuple[str, ...] = ()
    optional_env_vars: tuple[str, ...] = ()
    options: collections.abc.Mapping[str, object] = pydantic.Field(
        default_factory=dict
    )

    @pydantic.field_validator(
        "profiles",
        "tags",
        "allowed_hosts",
        "allowed_host_suffixes",
        "license_urls",
        "license_allowed_hosts",
        "caveats",
        "primary_keys",
        "required_env_vars",
        "optional_env_vars",
        mode="before",
    )
    @classmethod
    def convert_yaml_sequence(cls, value: object) -> object:
        """Convert a parsed YAML sequence to the immutable Python shape."""
        return tuple(value) if isinstance(value, list) else value

    @pydantic.model_validator(mode="after")
    def validate_scope(self) -> Self:
        """Check network boundaries and worker credential declarations."""
        if not all(map(public_hostname, self.license_allowed_hosts)):
            raise ValueError("Invalid provenance hostname allowlist")
        if len(set(self.license_urls)) != len(self.license_urls):
            raise ValueError("Duplicate license URL")
        for url in self.license_urls:
            if (
                provenance_host(url) not in self.license_allowed_hosts
                or "?" in url
            ):
                raise ValueError(
                    "License URL is outside its scope or has a query"
                )
        if not self.allowed_hosts and not self.allowed_host_suffixes:
            raise ValueError("declare at least one allowed hostname")
        for host in self.allowed_hosts + self.allowed_host_suffixes:
            if not _HOST.fullmatch(host) or ".." in host:
                raise ValueError("allowed hosts must be lowercase DNS names")
        parsed = urllib.parse.urlsplit(self.discovery_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
            or not self.allows_host(parsed.hostname)
        ):
            raise ValueError("discovery_url must be an in-scope HTTPS URL")
        requires_authorization = not self.respect_robots or (
            (self.enabled or self.enabled_with_env is not None)
            and self.pattern in {"multi_step_download", "paginated_api"}
        )
        if requires_authorization and not self.api_authorized.strip():
            raise ValueError("this pattern requires an authorization note")
        if (
            self.min_bytes is not None
            and self.max_bytes is not None
            and self.min_bytes > self.max_bytes
        ):
            raise ValueError("min_bytes must be no larger than max_bytes")
        env_names = self.required_env_vars + self.optional_env_vars
        if self.enabled_with_env is not None and (
            self.enabled or self.enabled_with_env not in self.optional_env_vars
        ):
            raise ValueError(
                "credential gating requires a disabled optional key"
            )
        if len(set(env_names)) != len(env_names):
            raise ValueError("duplicate worker environment name")
        for name in env_names:
            if (
                not _ENV_NAME.fullmatch(name)
                or name in _RESERVED_ENV_NAMES
                or name.startswith(_RESERVED_ENV_PREFIXES)
            ):
                raise ValueError("invalid or reserved worker environment name")
        if self.rate_limit_env_var is None:
            if self.keyed_rate_per_second is not None:
                raise ValueError("keyed rate requires rate_limit_env_var")
        elif (
            self.rate_limit_env_var not in env_names
            or self.keyed_rate_per_second is None
        ):
            raise ValueError("keyed rate requires a declared env name and rate")
        if self.allow_keyless_fallback and not self.api_authorized.strip():
            raise ValueError(
                "keyless fallback requires a documented public API"
            )
        if len(set(self.profiles)) != len(self.profiles) or any(
            not FEED_ID_PATTERN.fullmatch(profile) for profile in self.profiles
        ):
            raise ValueError("feed profiles must be distinct identifiers")
        if self.tier == "heavy" and self.backstop_full_fetch_hours is not None:
            raise ValueError("full-fetch backstops require a lightweight feed")
        object.__setattr__(self, "options", _freeze(self.options))
        return self

    def is_enabled(self, env: collections.abc.Mapping[str, str]) -> bool:
        """Check schedule eligibility without exposing a credential value."""
        return self.enabled or bool(
            self.enabled_with_env and env.get(self.enabled_with_env)
        )

    def allows_host(self, hostname: str) -> bool:
        """Return whether a normalized hostname is within the feed scope."""
        host = hostname.lower().rstrip(".")
        return host in self.allowed_hosts or any(
            host == suffix or host.endswith(f".{suffix}")
            for suffix in self.allowed_host_suffixes
        )


class _UniqueLoader(yaml.SafeLoader):
    def construct_mapping(
        self, node: yaml.nodes.MappingNode, deep: bool = False
    ) -> dict[object, object]:
        result: dict[object, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ConfigError("YAML keys must be strings")
            if key in result:
                raise ConfigError("YAML contains a duplicate mapping key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def _freeze(item: object) -> object:
    if isinstance(item, collections.abc.Mapping):
        return types.MappingProxyType(
            {key: _freeze(value) for key, value in item.items()}
        )
    if isinstance(item, list | tuple):
        return tuple(_freeze(value) for value in item)
    if item is None or isinstance(item, str | int | float | bool):
        return item
    raise ValueError("options must use JSON-compatible values")


def _load_yaml(path: pathlib.Path) -> object:
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueLoader)
    except (OSError, UnicodeError, yaml.YAMLError, ConfigError) as exc:
        raise ConfigError(
            f"Invalid or inaccessible YAML in {path.name}"
        ) from exc


def load_settings(root: pathlib.Path) -> Settings:
    """Load settings from the project root."""
    try:
        return Settings.model_validate(
            _load_yaml(root / "config/settings.yaml")
        )
    except pydantic.ValidationError as exc:
        raise ConfigError(_validation_summary("settings.yaml", exc)) from None


def load_feeds(root: pathlib.Path) -> dict[str, FeedConfig]:
    """Load non-template feed definitions and check worker secret ownership."""
    feeds: dict[str, FeedConfig] = {}
    env_names: set[str] = set()
    settings = (
        load_settings(root)
        if (root / "config/settings.yaml").exists()
        else Settings()
    )
    defaults = settings.model_dump(include=set(ProbePolicy.model_fields))
    for path in sorted((root / "config/feeds").glob("*.yaml")):
        if path.name.startswith("_"):
            continue
        try:
            data = _load_yaml(path)
            if isinstance(data, dict):
                data = {**defaults, **data}
            feed = FeedConfig.model_validate(data)
        except pydantic.ValidationError as exc:
            raise ConfigError(_validation_summary(path.name, exc)) from None
        if feed.feed_id != path.stem or path.is_symlink():
            raise ConfigError(f"Feed ID or path mismatch in {path.name}")
        names = set(feed.required_env_vars + feed.optional_env_vars)
        if env_names & names:
            raise ConfigError(f"Shared credential declaration in {path.name}")
        env_names.update(names)
        feeds[feed.feed_id] = feed
    return feeds


def _validation_summary(name: str, exc: pydantic.ValidationError) -> str:
    reasons = [
        ".".join(map(str, error["loc"])) + " " + error["msg"]
        for error in exc.errors(include_input=False, include_url=False)
    ]
    return f"Invalid {name}: {', '.join(reasons)}"
