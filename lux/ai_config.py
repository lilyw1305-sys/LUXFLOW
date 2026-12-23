"""Read AI service profiles without storing secrets in the file."""

from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
import re

from .ai_plan import PlanError, parse_json


_CONFIG_ROOT = Path(__file__).resolve().parents[1]
_LOCAL_CONFIG_PATH = _CONFIG_ROOT / "ai_providers.json"
DEFAULT_CONFIG_PATH = (_LOCAL_CONFIG_PATH if _LOCAL_CONFIG_PATH.is_file()
                       else _CONFIG_ROOT / "ai_providers.example.json")
LEGACY_CREDENTIAL = "LuxEditor/DeepSeek"
CODEX_PROVIDER_ID = "codex-cli"
CODEX_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_ID = re.compile(r"[a-zA-Z0-9_-]{1,40}\Z")
_ENV = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]{0,100}\Z")
_FIELDS = {"id", "name", "base_url", "model", "api_key_env", "requires_key", "tools", "stream",
           "stream_usage", "json_mode", "token_parameter", "max_tokens", "extra_body", "replay_fields"}
_RESERVED = {"model", "messages", "stream", "tools", "tool_choice", "response_format", "stream_options",
             "max_tokens", "max_completion_tokens", "n"}


@dataclass(frozen=True)
class AIProvider:
    id: str
    name: str
    endpoint: str
    model: str
    api_key_env: str = ""
    requires_key: bool = True
    tools: bool = True
    stream: bool = True
    stream_usage: bool = False
    json_mode: bool = True
    token_parameter: str = "max_tokens"
    max_tokens: int = 8192
    extra_body: dict = field(default_factory=dict)
    replay_fields: tuple[str, ...] = ()
    reasoning_effort: str = ""

    @property
    def is_codex(self) -> bool:
        return self.id == CODEX_PROVIDER_ID

    @property
    def credential_target(self) -> str:
        if self.is_codex:
            return "LuxEditor/AI/codex-cli"
        if self.id == "deepseek" and self.endpoint == "https://api.deepseek.com/chat/completions":
            return LEGACY_CREDENTIAL
        endpoint_key = sha256(self.endpoint.encode("utf-8")).hexdigest()[:24]
        return f"LuxEditor/AI/{self.id}/{endpoint_key}"


CODEX_PROVIDER = AIProvider(CODEX_PROVIDER_ID, "Codex CLI", "", "gpt-6-luna", requires_key=False,
                            reasoning_effort="max")

@dataclass(frozen=True)
class AIConfig:
    default: str
    providers: dict[str, AIProvider]

    def select(self, provider_id: str) -> AIProvider:
        return self.providers.get(provider_id) or self.providers[self.default]


def _text(item, key, maximum):
    value = item.get(key)
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in value)):
        raise ValueError(f"{key} 须为 1–{maximum} 个有效字符。")
    return value.strip()


def _endpoint(value: str) -> str:
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError as error:
        raise ValueError("base_url 格式无效。") from error
    if (not host or parts.username is not None or parts.password is not None
            or any(ch in value for ch in ("\\", "?", "#")) or any(ch.isspace() for ch in value)
            or parts.scheme != "https" and not (parts.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"))):
        raise ValueError("base_url 须为 HTTPS，或使用本机 HTTP。地址里不能包含密钥、查询参数或片段。")
    if port == 0:
        raise ValueError("base_url 端口无效。")
    value = value.rstrip("/")
    return value if value.endswith("/chat/completions") else value + "/chat/completions"


def _provider(item) -> AIProvider:
    if isinstance(item, dict) and item.get("id") == CODEX_PROVIDER_ID and "base_url" not in item:
        if item.keys() - {"id", "name", "model", "reasoning_effort"}:
            raise ValueError("Codex CLI 配置仅接受 id、name、model 和 reasoning_effort。")
        profile = {"name": CODEX_PROVIDER.name, "model": CODEX_PROVIDER.model,
                   "reasoning_effort": CODEX_PROVIDER.reasoning_effort} | item
        effort = profile["reasoning_effort"]
        if effort not in CODEX_EFFORTS:
            raise ValueError("Codex CLI 的 reasoning_effort 须为 low、medium、high、xhigh 或 max。")
        return AIProvider(CODEX_PROVIDER_ID, _text(profile, "name", 80), "", _text(profile, "model", 160),
                          requires_key=False, reasoning_effort=effort)
    if not isinstance(item, dict) or item.keys() - _FIELDS:
        raise ValueError("服务配置含有未知字段，或不是 JSON 对象。")
    identifier = _text(item, "id", 40)
    if identifier == CODEX_PROVIDER_ID:
        raise ValueError("Codex CLI 使用本机程序，无需配置 base_url。")
    if not _ID.fullmatch(identifier):
        raise ValueError("id 只接受字母、数字、下划线和连字符。")
    values = {}
    for key, default in (("requires_key", True), ("tools", True), ("stream", True),
                         ("stream_usage", False), ("json_mode", True)):
        value = item.get(key, default)
        if type(value) is not bool:
            raise ValueError(f"{key} 须为布尔值。")
        values[key] = value
    env = item.get("api_key_env", "")
    if not isinstance(env, str) or env and not _ENV.fullmatch(env):
        raise ValueError("api_key_env 须为环境变量名。")
    token_parameter = item.get("token_parameter", "max_tokens")
    if token_parameter not in ("max_tokens", "max_completion_tokens", ""):
        raise ValueError("token_parameter 须为 max_tokens、max_completion_tokens 或空字符串。")
    limit = item.get("max_tokens", 8192)
    if type(limit) is not int or not 1 <= limit <= 100_000:
        raise ValueError("max_tokens 须为 1–100000 的整数。")
    extra = item.get("extra_body", {})
    if not isinstance(extra, dict) or extra.keys() & _RESERVED:
        raise ValueError("extra_body 须为 JSON 对象，且不能覆盖标准请求字段。")
    replay = item.get("replay_fields", [])
    if not isinstance(replay, list) or any(key not in ("reasoning_content", "extra_content") for key in replay):
        raise ValueError("replay_fields 只接受 reasoning_content 和 extra_content。")
    return AIProvider(identifier, _text(item, "name", 80), _endpoint(_text(item, "base_url", 1200)),
                      _text(item, "model", 160), api_key_env=env, token_parameter=token_parameter,
                      max_tokens=limit, extra_body=extra, replay_fields=tuple(dict.fromkeys(replay)), **values)


def load_ai_config(path: str | Path = DEFAULT_CONFIG_PATH) -> AIConfig:
    path = Path(path)
    try:
        with path.open("rb") as file:
            data = file.read(131_073)
        if len(data) > 131_072:
            raise ValueError("配置文件过大。")
        config = parse_json(data.decode("utf-8-sig"))
        if not isinstance(config, dict) or config.keys() != {"default_provider", "providers"}:
            raise ValueError("顶层需要 default_provider 和 providers。")
        if not isinstance(config["providers"], list) or len(config["providers"]) > 50:
            raise ValueError("providers 须为至多包含 50 个服务的列表。")
        profiles = {}
        for index, item in enumerate(config["providers"], 1):
            try:
                profile = _provider(item)
                if profile.id in profiles:
                    raise ValueError("id 重复。")
            except ValueError as error:
                raise ValueError(f"第 {index} 个服务的配置有误。{error}") from error
            profiles[profile.id] = profile
        profiles.setdefault(CODEX_PROVIDER_ID, CODEX_PROVIDER)
        default = config["default_provider"]
        if not isinstance(default, str) or default not in profiles:
            raise ValueError("default_provider 未指向已定义的服务。")
        return AIConfig(default, profiles)
    except OSError as error:
        raise ValueError(f"无法读取 AI 配置文件「{path.name}」。") from error
    except (UnicodeError, PlanError) as error:
        raise ValueError(f"AI 配置文件「{path.name}」不是有效的 UTF-8 JSON。") from error
