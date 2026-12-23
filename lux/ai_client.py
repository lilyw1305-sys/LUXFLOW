"""AI requests and local Windows credential storage."""

import ctypes
from ctypes import POINTER, Structure, byref, cast, string_at, wintypes
from dataclasses import dataclass
import json
import re
import sys

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .ai_codex import CodexProcess, tool_stage
from .ai_config import AIProvider, LEGACY_CREDENTIAL
from .ai_plan import PlanError, parse_json


MAX_RESPONSE_BYTES = 512 * 1024
MAX_STREAM_BYTES = 8 * 1024 * 1024
REQUEST_TIMEOUT_MS = 90_000


class _Credential(Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", POINTER(wintypes.BYTE)),
        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", wintypes.LPVOID),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


class CredentialStore:
    def __init__(self, target: str = LEGACY_CREDENTIAL):
        self.target = target

    @staticmethod
    def _api():
        if sys.platform != "win32":
            raise OSError("API Key 存储需要 Windows 凭据管理器。")
        api = ctypes.WinDLL("Advapi32", use_last_error=True)
        api.CredReadW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, POINTER(POINTER(_Credential)))
        api.CredReadW.restype = wintypes.BOOL
        api.CredWriteW.argtypes = (POINTER(_Credential), wintypes.DWORD)
        api.CredWriteW.restype = wintypes.BOOL
        api.CredFree.argtypes = (wintypes.LPVOID,)
        api.CredFree.restype = None
        api.CredDeleteW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
        api.CredDeleteW.restype = wintypes.BOOL
        return api

    def read(self) -> str:
        api = self._api()
        credential = POINTER(_Credential)()
        if not api.CredReadW(self.target, 1, 0, byref(credential)):  # CRED_TYPE_GENERIC
            if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND
                return ""
            raise OSError("无法读取 Windows 中的 AI 服务凭据。")
        try:
            value = credential.contents
            return string_at(value.CredentialBlob, value.CredentialBlobSize).decode("ascii")
        except UnicodeDecodeError as error:
            raise OSError("Windows 中的 AI 服务凭据格式无效。") from error
        finally:
            api.CredFree(credential)

    def save(self, key: str) -> None:
        encoded = verify_key(key)
        secret = (wintypes.BYTE * len(encoded)).from_buffer_copy(encoded)
        credential = _Credential(Type=1, TargetName=self.target, CredentialBlobSize=len(encoded),
                                 CredentialBlob=cast(secret, POINTER(wintypes.BYTE)), Persist=2, UserName="LuxEditor AI")
        try:
            if not self._api().CredWriteW(byref(credential), 0):
                raise OSError("无法将 API Key 保存到 Windows 凭据管理器。")
        finally:
            secret[:] = [0] * len(secret)

    def clear(self) -> None:
        if not self._api().CredDeleteW(self.target, 1, 0) and ctypes.get_last_error() != 1168:
            raise OSError("无法删除 Windows 中的 AI 服务凭据。")


def verify_key(key: str) -> bytes:
    if not key or len(key) > 512 or any(not 33 <= ord(char) <= 126 for char in key):
        raise ValueError("请输入 API Key。")
    return key.encode("ascii")


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    cached_tokens: int
    output_tokens: int

    @classmethod
    def from_response(cls, usage):
        if not isinstance(usage, dict):
            return None
        details = usage.get("prompt_tokens_details")
        fallback = details.get("cached_tokens", usage.get("cached_tokens")) if isinstance(details, dict) else usage.get("cached_tokens")
        values = (usage.get("prompt_tokens"), usage.get("prompt_cache_hit_tokens", fallback),
                  usage.get("completion_tokens"))
        if all(type(value) is int and value >= 0 for value in values) and values[1] <= values[0]:
            return cls(*values)
        return None


class InvalidJsonReply(PlanError):
    pass


def _decode_answer(content, finish_reason):
    if finish_reason == "length":
        raise InvalidJsonReply("AI 服务的方案超出输出长度，请缩小任务范围后重试。")
    if finish_reason != "stop":
        raise PlanError("AI 服务未返回完整的灯效方案。")
    if not isinstance(content, str) or not content.strip():
        raise InvalidJsonReply("AI 服务返回了空方案。")
    if fenced := _JSON_FENCE.fullmatch(content.strip()):
        content = fenced[1]
    try:
        return parse_json(content)
    except PlanError as error:
        raise InvalidJsonReply(str(error)) from error


def decode_completion(body: bytes, *, allow_tools=False, replay_fields=()) -> tuple[object, TokenUsage | None]:
    try:
        envelope = parse_json(body.decode("utf-8"))
        choice, = envelope["choices"]
        message = choice["message"]
        content = message.get("content")
        reason = choice["finish_reason"]
    except PlanError:
        raise
    except (TypeError, ValueError, KeyError, AttributeError) as error:
        raise PlanError("AI 服务返回了无法识别的响应。") from error
    usage = TokenUsage.from_response(envelope.get("usage"))
    if calls := message.get("tool_calls"):
        if not allow_tools or reason != "tool_calls":
            raise PlanError("AI 服务未返回完整的灯效方案。")
        return _tool_turn(content, calls, message, replay_fields), usage
    return _decode_answer(content, reason), usage


_JSON_VALUE = json.JSONDecoder()
_STRING_PREFIX = re.compile(r'(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*')
_JSON_FENCE_START = re.compile(r"\x60{3}(?:json)?[ \t]*\r?\n", re.IGNORECASE)
_JSON_FENCE = re.compile(r"\x60{3}(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*\x60{3}", re.IGNORECASE | re.DOTALL)


def _reply_preview(content: str) -> str:
    """Read the opening part of the top-level message string from unfinished JSON."""
    rest = content.lstrip()
    if wrapper := _JSON_FENCE_START.match(rest):
        rest = rest[wrapper.end():].lstrip()
    if not rest.startswith("{"):
        return ""
    rest = rest[1:].lstrip()
    try:
        while rest.startswith('"'):
            name, end = _JSON_VALUE.raw_decode(rest)
            rest = rest[end:].lstrip()
            if not rest.startswith(":"):
                break
            rest = rest[1:].lstrip()
            if name == "message" and rest.startswith('"'):
                # Discard incomplete escape sequences, including half of a Unicode surrogate pair.
                value = json.loads('"' + _STRING_PREFIX.match(rest[1:6013])[0] + '"')
                return value[:1000].encode("utf-8", "ignore").decode("utf-8").lstrip()
            _, end = _JSON_VALUE.raw_decode(rest)
            rest = rest[end:].lstrip()
            if not rest.startswith(","):
                break
            rest = rest[1:].lstrip()
    except ValueError:
        pass
    return ""


class CompletionStream:
    def __init__(self, *, allow_tools=False, replay_fields=()):
        self._buffer = b""
        self._event: list[bytes] = []
        self.content = ""
        self.reason = None
        self.usage = None
        self.done = False
        self.stage = ""
        self.allow_tools = allow_tools
        self.replay_fields = replay_fields
        self.thinking: list[str] = []
        self.metadata: dict = {}
        self.calls: dict[int, dict] = {}

    def feed(self, data: bytes) -> bool:
        """Consume complete SSE events without assuming a network read ends at a line or UTF-8 boundary."""
        *lines, self._buffer = (self._buffer + data).split(b"\n")
        active = False
        for raw in lines:
            line = raw.removesuffix(b"\r")
            if line.startswith(b"data:"):
                self._event.append(line[5:].removeprefix(b" "))
            elif not line and self._event:
                event = b"\n".join(self._event)
                self._event.clear()
                active = self._consume(event) or active
        return active

    def _consume(self, data: bytes) -> bool:
        if self.done:
            raise PlanError("AI 服务在流结束后返回了额外数据。")
        if data == b"[DONE]":
            self.done = True
            return True
        try:
            envelope = parse_json(data.decode("utf-8"))
            usage = TokenUsage.from_response(envelope.get("usage"))
            if usage is not None:
                self.usage = usage
            choices = envelope["choices"]
            if choices == []:
                return usage is not None
            choice, = choices
            delta = choice["delta"]
            if calls := delta.get("tool_calls"):
                self._merge_calls(calls)
            thinking = delta.get("reasoning_content") or ""
            if self.allow_tools and "reasoning_content" in self.replay_fields and isinstance(thinking, str) and thinking:
                self.thinking.append(thinking)
            if self.allow_tools and "extra_content" in self.replay_fields and isinstance(delta.get("extra_content"), dict):
                self.metadata["extra_content"] = delta["extra_content"]
            part = delta.get("content") or ""
            if not isinstance(part, str):
                raise ValueError
            if calls:
                self.stage = tool_stage(self.calls[calls[-1]["index"]]["function"]["name"])
            elif part:
                self.stage = "正在接收回复"
            elif thinking:
                self.stage = "正在分析需求"
            self.content += part
            if len(self.content) > MAX_RESPONSE_BYTES:
                raise PlanError("AI 服务的响应超出大小限制。")
            reason = choice.get("finish_reason")
            if reason is not None:
                self.reason = reason
            return bool(part or reason or thinking or calls)
        except PlanError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            raise InvalidJsonReply("AI 服务返回了无法识别的流式响应。") from error

    def _merge_calls(self, calls):
        if not self.allow_tools:
            raise PlanError("AI 服务在未启用工具时返回了工具调用。")
        for part in calls:
            index = part["index"]
            if type(index) is not int or not 0 <= index < 6:
                raise PlanError("AI 服务返回了过多工具调用。")
            call = self.calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            if part.get("type", "function") != "function":
                raise PlanError("AI 服务返回了不支持的工具类型。")
            call["id"] += part.get("id") or ""
            function = part.get("function") or {}
            for field in ("name", "arguments"):
                call["function"][field] += function.get(field) or ""
            if "extra_content" in self.replay_fields:
                for block, collected in ((part, call), (function, call["function"])):
                    if isinstance(block.get("extra_content"), dict):
                        collected["extra_content"] = block["extra_content"]

    def result(self):
        if not self.done and (self.reason is None or self._buffer.strip() or self._event):
            raise InvalidJsonReply("AI 服务的回复流提前结束。")
        if self.reason == "tool_calls" and self.calls:
            calls = [self.calls[i] for i in sorted(self.calls)]
            metadata = self.metadata | {"reasoning_content": "".join(self.thinking)}
            return _tool_turn(self.content, calls, metadata, self.replay_fields), self.usage
        if self.calls:
            raise PlanError("AI 服务未完成工具调用。")
        return _decode_answer(self.content, self.reason), self.usage


@dataclass(frozen=True)
class ToolTurn:
    message: dict


def _tool_turn(content, calls, metadata, replay_fields) -> ToolTurn:
    try:
        if not isinstance(calls, list) or not 1 <= len(calls) <= 6:
            raise ValueError
        clean = []
        ids = set()
        for call in calls:
            identifier, function = call["id"], call["function"]
            name, arguments = function["name"], function["arguments"]
            if (call.get("type", "function") != "function" or not isinstance(identifier, str) or not identifier
                    or identifier in ids or not isinstance(name, str) or not name or not isinstance(arguments, str)):
                raise ValueError
            ids.add(identifier)
            item = {"id": identifier, "type": "function", "function": {"name": name, "arguments": arguments}}
            if "extra_content" in replay_fields:
                for block, collected in ((call, item), (function, item["function"])):
                    if isinstance(block.get("extra_content"), dict):
                        collected["extra_content"] = block["extra_content"]
            clean.append(item)
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise PlanError("AI 服务未返回有效的工具调用。") from error
    message = {"role": "assistant", "content": content if isinstance(content, str) and content else None, "tool_calls": clean}
    for field in replay_fields:
        value = metadata.get(field)
        if isinstance(value, str if field == "reasoning_content" else dict):
            message[field] = value
    return ToolTurn(message)


def _authenticated_request(endpoint: str, key: str) -> QNetworkRequest:
    request = QNetworkRequest(QUrl(endpoint))
    if key:
        request.setRawHeader(b"Authorization", b"Bearer " + verify_key(key))
    request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
    request.setAttribute(QNetworkRequest.Attribute.CacheSaveControlAttribute, False)
    return request


class AIClient(QObject):
    received = Signal(object)
    failed = Signal(str)
    usage = Signal(object)
    partial = Signal(str)
    progress = Signal(str)
    tools_requested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._network = QNetworkAccessManager(self)
        self._codex = CodexProcess(self)
        self._codex.completed.connect(self._codex_finished)
        self._codex.partial.connect(self._show_partial)
        self._codex.progress.connect(self._report)
        self._codex.failed.connect(self.failed.emit)
        self._timer = QTimer(self, singleShot=True, interval=REQUEST_TIMEOUT_MS)
        self._timer.timeout.connect(self._timeout)
        self._reply = None
        self._body = bytearray()
        self._stream: CompletionStream | None = None
        self._response_bytes = 0
        self._allow_tools = False
        self._replay_fields = ()
        self._partial = ""
        self._stage = ""
        self.response_text = ""
        self.retryable_failure = False

    @property
    def busy(self) -> bool:
        return self._reply is not None or self._codex.busy

    def request(self, provider: AIProvider, key: str, messages: list[dict], *, max_tokens=None, tools=None,
                tool_handler=None) -> None:
        if self.busy:
            raise RuntimeError("已有一个 AI 服务请求正在进行。")
        self.retryable_failure = False
        self._partial = self.response_text = ""
        self._stage = ""
        if provider.is_codex:
            self._codex.request(provider, messages, tools, tool_handler)
            return
        if provider.requires_key or key:
            verify_key(key)
        options = provider.extra_body | {"model": provider.model, "messages": messages, "stream": provider.stream}
        if provider.json_mode:
            options["response_format"] = {"type": "json_object"}
        if provider.token_parameter:
            options[provider.token_parameter] = min(provider.max_tokens, max_tokens) if max_tokens else provider.max_tokens
        if provider.stream and provider.stream_usage:
            options["stream_options"] = {"include_usage": True}
        allow_tools = bool(tools) and provider.tools
        if allow_tools:
            options["tools"] = tools
        payload = json.dumps(options, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        if len(payload) > 1024 * 1024:
            raise ValueError("当前节目摘要过大。请缩小任务范围。")
        request = _authenticated_request(provider.endpoint, key)
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        if provider.stream:
            request.setRawHeader(b"Accept", b"text/event-stream")
        self._body.clear()
        self._allow_tools = allow_tools
        self._replay_fields = provider.replay_fields
        self._stream = (CompletionStream(allow_tools=allow_tools, replay_fields=provider.replay_fields)
                        if provider.stream else None)
        self._response_bytes = 0
        reply = self._network.post(request, payload)
        self._reply = reply
        reply.setReadBufferSize(65536)
        reply.requestSent.connect(lambda: self._report("请求已发送，等待服务响应") if reply is self._reply else None)
        reply.readyRead.connect(lambda: self._read(reply))
        reply.finished.connect(lambda: self._finished(reply))
        self._timer.start()

    def cancel(self) -> None:
        self._codex.cancel()
        reply, self._reply = self._reply, None
        self._timer.stop()
        self._body.clear()
        self._stream = None
        self._partial = self.response_text = ""
        if reply is not None:
            reply.abort()
            reply.deleteLater()

    def _timeout(self):
        self.cancel()
        self.failed.emit("连接 AI 服务超时。请检查网络后重试。")

    def _report(self, stage):
        if stage and stage != self._stage:
            self._stage = stage
            self.progress.emit(stage)

    def _show_partial(self, content):
        if self._codex.busy:
            self._report("正在接收回复")
            if not self._codex.busy:
                return
        preview = _reply_preview(content)
        if preview and preview != self._partial:
            self._partial = preview
            self.partial.emit(preview)

    def _codex_finished(self, content, usage):
        try:
            result = _decode_answer(content, "stop")
        except PlanError as error:
            self.retryable_failure = isinstance(error, InvalidJsonReply)
            self.failed.emit(str(error))
            return
        self.response_text = content
        tokens = TokenUsage.from_response({
            "prompt_tokens": usage.get("inputTokens"),
            "cached_tokens": usage.get("cachedInputTokens"),
            "completion_tokens": usage.get("outputTokens"),
        }) if isinstance(usage, dict) else None
        self.usage.emit(tokens)
        self.received.emit(result)

    def _read(self, reply):
        if reply is not self._reply:
            return
        data = bytes(reply.readAll())
        self._response_bytes += len(data)
        if self._response_bytes > (MAX_STREAM_BYTES if self._stream is not None else MAX_RESPONSE_BYTES):
            self.cancel()
            self.failed.emit("AI 服务的响应超出大小限制。")
            return
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if self._stream is None:
            self._body.extend(data)
            if status == 200 and data:
                self._report("正在接收回复")
        elif status in (None, 200) and data:
            try:
                if self._stream.feed(data):
                    self._timer.start()
                    self._report(self._stream.stage)
                    if reply is not self._reply:
                        return
                    self._show_partial(self._stream.content)
                    # Some gateways keep the transport open long after the SSE terminator.
                    if reply is self._reply and self._stream.done and status == 200:
                        self._finish_reply(reply)
            except PlanError as error:
                self.cancel()
                self.retryable_failure = isinstance(error, InvalidJsonReply)
                self.failed.emit(str(error))

    def _finished(self, reply):
        self._read(reply)
        if reply is self._reply:
            self._finish_reply(reply)

    def _finish_reply(self, reply):
        self._reply = None
        self._timer.stop()
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        network_error = reply.error()
        if not reply.isFinished():
            reply.abort()
        reply.deleteLater()
        body = bytes(self._body)
        self._body.clear()
        stream, self._stream = self._stream, None
        if status != 200:
            messages = {
                401: "AI 服务拒绝了 API Key。请在设置中检查。",
                402: "AI 服务拒绝了本次请求（HTTP 402）。",
                403: "AI 服务拒绝了此请求。",
                429: "AI 服务请求过于频繁。请稍后重试。",
            }
            fallback = f"AI 服务请求失败（HTTP {status}）。" if status else "无法连接 AI 服务。请检查网络。"
            self.failed.emit(messages.get(status, fallback))
        elif network_error != QNetworkReply.NetworkError.NoError:
            self.failed.emit("AI 服务连接中断。请重试。")
        else:
            try:
                result, usage = (stream.result() if stream is not None else decode_completion(
                    body, allow_tools=self._allow_tools, replay_fields=self._replay_fields))
            except PlanError as error:
                self.retryable_failure = isinstance(error, InvalidJsonReply)
                self.failed.emit(str(error))
            else:
                if stream is not None:
                    self.response_text = stream.content
                self.usage.emit(usage)
                if isinstance(result, ToolTurn):
                    self.tools_requested.emit(result)
                else:
                    self.received.emit(result)
