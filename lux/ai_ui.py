"""Right-hand panel and settings for the lighting assistant."""

from dataclasses import dataclass, replace
from math import ceil
from os import environ
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QEvent, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFontMetricsF, QTextOption
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QTextEdit, QVBoxLayout, QWidget,
)

from .ai_plan import (
    EDITOR_TOOLS, ConversationTurn, EditContext, MAX_HISTORY_TURNS, MAX_PROMPT_LENGTH, PlanError, Reply,
    build_messages, compact_json, parse_json, run_editor_tool, validate_reply,
)
from .chrome import ElidedLabel, FramelessDialog
from .ai_client import AIClient, CredentialStore, TokenUsage, ToolTurn
from .ai_config import AIProvider, DEFAULT_CONFIG_PATH, load_ai_config
from .hardware import group_label


class _AssistantPrompt(QPlainTextEdit):
    submitted = Signal()
    _return_keys = (Qt.Key.Key_Return, Qt.Key.Key_Enter)

    def __init__(self):
        super().__init__()
        self._composing = False

    def inputMethodEvent(self, event):
        self._composing = bool(event.preeditString())
        super().inputMethodEvent(event)

    def event(self, event):
        if event.type() == QEvent.Type.ShortcutOverride and event.key() in self._return_keys:
            # In the layout workspace, Return is also the shortcut for finishing a drawing.
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if event.key() in self._return_keys:
            if self._composing:
                event.accept()
                return
            if modifiers == Qt.KeyboardModifier.NoModifier:
                event.accept()
                if not event.isAutoRepeat():
                    self.submitted.emit()
                return
        super().keyPressEvent(event)


class _ChatBubble(QWidget):
    def __init__(self, text: str, *, own: bool):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setProperty("chatSide", "own" if own else "assistant")
        content = QVBoxLayout(self)
        content.setContentsMargins(10, 8, 10, 8)
        self.editor = QTextEdit()
        self.editor.setObjectName("assistantBubbleText")
        self.editor.setAcceptRichText(False)
        self.editor.setReadOnly(True)
        self.editor.setFrameShape(QFrame.Shape.NoFrame)
        self.editor.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.setLineWrapMode(QTextEdit.LineWrapMode.FixedPixelWidth)
        self.editor.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.editor.document().setDocumentMargin(0)
        content.addWidget(self.editor)
        self.set_text(text)

    def set_text(self, text: str):
        self.editor.setPlainText(text)
        side = "你" if self.property("chatSide") == "own" else "助手"
        self.editor.setAccessibleName(f"{side}：{text}")
        self._fit_width = None

    def fit(self, max_width: int) -> None:
        self.editor.ensurePolished()
        font = self.editor.font()
        if self._fit_width == (max_width, font):
            return
        margins = self.layout().contentsMargins()
        padding = margins.left() + margins.right()
        metrics = QFontMetricsF(font, self.editor)
        natural_width = max(map(metrics.horizontalAdvance, self.editor.toPlainText().split("\n")))
        width = min(max_width - padding, ceil(natural_width) + 2)
        # Fix the wrap width before measuring height. A hidden or resizing viewport can be one layout pass behind.
        self.editor.setLineWrapColumnOrWidth(width)
        height = ceil(self.editor.document().size().height()) + 2
        self.editor.setFixedSize(width, height)
        self.setFixedSize(width + padding, height + margins.top() + margins.bottom())
        self._fit_width = max_width, font


class _ChatLog(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setObjectName("assistantChat")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setAccessibleName("AI 对话")
        body = QWidget()
        body.setObjectName("assistantChatBody")
        self.messages = QVBoxLayout(body)
        self.messages.setContentsMargins(9, 10, 9, 10)
        self.messages.setSpacing(9)
        self.messages.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(body)
        self.bubbles: list[_ChatBubble] = []
        self._follow_latest = True
        scroll = self.verticalScrollBar()
        scroll.rangeChanged.connect(self._scroll_after_layout)
        scroll.actionTriggered.connect(self._stop_following)
        self.empty = QLabel("可以选中时间轴片段，再描述要修改的效果。")
        self.empty.setObjectName("assistantEmpty")
        self.empty.setWordWrap(True)
        self.messages.addWidget(self.empty)

    def add_message(self, text: str, *, own=False):
        self.empty.hide()
        bubble = _ChatBubble(text, own=own)
        viewport = bubble.editor.viewport()
        viewport.setProperty("assistantBubbleViewport", True)
        viewport.installEventFilter(self)
        side = Qt.AlignmentFlag.AlignRight if own else Qt.AlignmentFlag.AlignLeft
        self.messages.addWidget(bubble, alignment=side)
        self._follow_latest = True
        self.bubbles.append(bubble)
        if len(self.bubbles) > 100:
            self._remove(self.bubbles.pop(0))
        bubble.fit(self._bubble_width())
        QTimer.singleShot(0, self._scroll_to_latest)
        return bubble

    def update_message(self, bubble, text: str):
        if bubble.editor.toPlainText() != text:
            bubble.set_text(text)
            bubble.fit(self._bubble_width())
            self._scroll_after_layout()

    def remove_message(self, bubble):
        self.bubbles.remove(bubble)
        self._remove(bubble)
        if not self.bubbles:
            self.empty.show()

    def _scroll_to_latest(self):
        if self._follow_latest:
            scroll = self.verticalScrollBar()
            scroll.setValue(scroll.maximum())

    def _scroll_after_layout(self, *_):
        if self._follow_latest:
            QTimer.singleShot(0, self._scroll_to_latest)

    def _stop_following(self, *_):
        self._follow_latest = False

    def _fit_bubbles(self):
        width = self._bubble_width()
        for bubble in self.bubbles:
            bubble.fit(width)

    def _bubble_width(self):
        margins = self.messages.contentsMargins()
        return max(80, int((self.viewport().width() - margins.left() - margins.right()) * 0.88))

    def _remove(self, bubble):
        self.messages.removeWidget(bubble)
        bubble.hide()
        bubble.deleteLater()

    def clear(self):
        for bubble in self.bubbles:
            self._remove(bubble)
        self.bubbles.clear()
        self.empty.show()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_bubbles()

    def wheelEvent(self, event):
        self._stop_following()
        super().wheelEvent(event)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Wheel and watched.property("assistantBubbleViewport"):
            self.wheelEvent(event)
            return True
        return super().eventFilter(watched, event)


def provider_key(provider: AIProvider) -> str:
    if provider.is_codex:
        return ""
    return (CredentialStore(provider.credential_target).read()
            or (environ.get(provider.api_key_env, "").strip() if provider.api_key_env else ""))


class AISettings(FramelessDialog):
    def __init__(self, path: Path, selected_id: str, parent=None):
        super().__init__(parent, resizable=False)
        self.setWindowTitle("AI 助手设置")
        self.resize(535, 330)
        self.path = path
        self.client = AIClient(self)
        content = QWidget()
        layout = QVBoxLayout(content)
        self.profile = QComboBox()
        self.profile.setAccessibleName("AI 服务")
        layout.addWidget(self.profile)
        self.endpoint = ElidedLabel()
        self.endpoint.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.endpoint)
        files = QHBoxLayout()
        self.path_label = ElidedLabel()
        self.path_label.setTextFormat(Qt.TextFormat.PlainText)
        files.addWidget(self.path_label, 1)
        choose = QPushButton("选择 JSON…")
        choose.clicked.connect(self._choose_config)
        files.addWidget(choose)
        edit = QPushButton("打开配置")
        edit.clicked.connect(self._open_config)
        files.addWidget(edit)
        reload = QPushButton("重新加载")
        reload.clicked.connect(lambda: self._load(self.selected_id))
        files.addWidget(reload)
        layout.addLayout(files)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setMaxLength(512)
        self.key.setAccessibleName("API Key")
        layout.addWidget(self.key)
        self.quick_draft = QCheckBox("首份草稿校验通过后立即取出，仍由我决定是否应用")
        self.quick_draft.setToolTip("停止后续生成，可能跳过助手的进一步完善。仅对有本机校验结果的请求生效。")
        layout.addWidget(self.quick_draft)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Close)
        self.save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save_button.setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        self.test_button = buttons.addButton("测试连接", QDialogButtonBox.ButtonRole.ActionRole)
        self.clear_button = buttons.addButton("删除已存密钥", QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(buttons)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        self.test_button.clicked.connect(self._test)
        self.clear_button.clicked.connect(self._clear)
        self.client.received.connect(self._test_result)
        self.client.failed.connect(self._report)
        self.profile.currentIndexChanged.connect(self._refresh_profile)
        self.set_client_widget(content)
        self._load(selected_id)

    @property
    def selected_id(self):
        provider = self.profile.currentData()
        return provider.id if provider is not None else ""

    def _load(self, selected_id):
        self.path_label.setText(self.path.name)
        self.path_label.setToolTip(str(self.path))
        self.profile.clear()
        try:
            config = load_ai_config(self.path)
        except ValueError as error:
            self._refresh_profile()
            self._report(str(error))
            return
        for provider in config.providers.values():
            self.profile.addItem(provider.name, provider)
        selected = config.select(selected_id)
        self.profile.setCurrentIndex(next(i for i in range(self.profile.count())
                                          if self.profile.itemData(i).id == selected.id))
        self._refresh_profile()

    def _choose_config(self):
        selected, _ = QFileDialog.getOpenFileName(self, "选择 AI 助手配置文件", str(self.path.parent), "JSON 文件 (*.json)")
        if selected:
            previous = self.selected_id
            self.path = Path(selected)
            self._load(previous)

    def _open_config(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path))):
            self._report("无法打开配置文件。可使用文本编辑器打开配置路径。")

    def _refresh_profile(self):
        self.client.cancel()
        self.key.clear()
        provider = self.profile.currentData()
        uses_key = provider is not None and not provider.is_codex
        self.key.setVisible(uses_key)
        self.key.setEnabled(uses_key)
        self.clear_button.setVisible(uses_key)
        self.clear_button.setEnabled(False)
        if provider is None:
            self.endpoint.clear()
            self._report("请选择有效的 AI 配置文件。")
            return
        if provider.is_codex:
            self.endpoint.setText(f"{provider.model} · {provider.reasoning_effort} · 本机 Codex CLI")
            self.endpoint.setToolTip("")
            self._report("使用本机 Codex CLI 的登录状态，无需填写 API Key。")
            return
        self.endpoint.setText(f"{provider.model} · {provider.endpoint}")
        self.endpoint.setToolTip(provider.endpoint)
        try:
            saved = bool(CredentialStore(provider.credential_target).read())
        except OSError:
            saved = False
        self.clear_button.setEnabled(saved)
        placeholder = "已保存 API Key，可输入新密钥替换" if saved else "输入此服务的 API Key"
        if not saved and provider.api_key_env:
            placeholder += f"（或设置 {provider.api_key_env}）"
        self.key.setPlaceholderText(placeholder)
        self._report("在此输入的密钥保存在 Windows 凭据管理器。")

    def _report(self, text: str):
        enabled = self.profile.currentData() is not None
        self.test_button.setEnabled(enabled)
        self.save_button.setEnabled(enabled)
        self.status.setText(text)

    def _save(self):
        provider = self.profile.currentData()
        if provider is None:
            return
        try:
            key = self.key.text().strip()
            if key:
                CredentialStore(provider.credential_target).save(key)
        except (ValueError, OSError) as error:
            self._report(str(error))
            return
        self.key.clear()
        self.accept()

    def _clear(self):
        provider = self.profile.currentData()
        if provider is None or provider.is_codex:
            return
        try:
            CredentialStore(provider.credential_target).clear()
        except OSError as error:
            self._report(str(error))
            return
        self._refresh_profile()
        self._report("已删除此服务保存的 API Key。")

    def _test(self):
        provider = self.profile.currentData()
        if provider is None:
            return
        try:
            key = self.key.text().strip() or provider_key(provider)
            self.client.request(provider, key, [{"role": "user", "content": '请只返回以下 JSON：{"ok":true}'}],
                                max_tokens=2048)
        except (ValueError, OSError, RuntimeError) as error:
            self._report(str(error))
            return
        self.test_button.setEnabled(False)
        self.save_button.setEnabled(False)
        self.status.setText("正在测试连接…")

    def _test_result(self, result):
        ok = isinstance(result, dict) and result.get("ok") is True
        self._report("连接成功。" if ok else "服务已响应，连接测试未收到预期格式。")

    def done(self, code: int):
        self.client.cancel()
        self.key.clear()
        super().done(code)


@dataclass(frozen=True)
class _Request:
    context: EditContext
    provider: AIProvider
    token: tuple
    text: str
    user_message: str
    base_messages: list[dict]
    messages: list[dict]
    repaired: bool = False
    tool_rounds: int = 0
    tool_results: tuple[dict, ...] = ()
    checked_plan: dict | None = None


class _Activity(QFrame):
    """Show measured time and real client/tool events, never a guessed percentage."""

    def __init__(self):
        super().__init__()
        self.setObjectName("assistantActivity")
        box = QVBoxLayout(self)
        box.setContentsMargins(10, 9, 10, 9)
        box.setSpacing(6)
        row = QHBoxLayout()
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setObjectName("activityTitle")
        self.title.setWordWrap(True)
        row.addWidget(self.title, 1)
        self.clock = QLabel()
        self.clock.setObjectName("activityClock")
        row.addWidget(self.clock)
        box.addLayout(row)
        pulse = QProgressBar()
        pulse.setRange(0, 0)
        pulse.setObjectName("activityPulse")
        pulse.setFixedHeight(3)
        pulse.setTextVisible(False)
        box.addWidget(pulse)
        self.detail = QLabel()
        self.detail.setObjectName("activityDetail")
        self.detail.setWordWrap(True)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.detail)
        self.take = QPushButton("提前取出已校验草稿")
        self.take.setToolTip("停止等待最终答复，取出最近通过校验的草稿。可先预览，再决定是否应用。")
        box.addWidget(self.take)
        self.timer = QTimer(self, interval=250)
        self.timer.timeout.connect(self.tick)
        self.events = []
        self.hide()

    def start(self, provider):
        self.start_time = monotonic()
        self.events.clear()
        self.note = "等待服务响应 · 可随时取消"
        self.take.hide()
        self.timer.start()
        self.stage(f"正在连接 {provider}")
        self.show()

    def stage(self, title, note=None):
        if note:
            self.note = note
        self.changed = monotonic()
        self.title.setText(title)
        self.tick()
        self.events.append(f"{self.clock.text()}  {title}")
        self.setToolTip("\n".join(self.events[-12:]))

    def tick(self):
        now = monotonic()
        minutes, seconds = divmod(int(now - self.start_time), 60)
        self.clock.setText(f"{minutes:02d}:{seconds:02d}")
        self.clock.setAccessibleName(f"已用时 {minutes} 分 {seconds} 秒")
        quiet = int(now - self.changed)
        self.detail.setText(self.note + (f"\n此阶段已持续 {quiet} 秒，可随时取消" if quiet >= 15 else ""))

    def stop(self):
        self.timer.stop()
        self.hide()


class AssistantPanel(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.settings = QSettings("LuxEditor", "LightingEditor")
        self.provider: AIProvider | None = None
        self.client = AIClient(self)
        self.client.received.connect(self._received)
        self.client.failed.connect(self._failed)
        self.client.usage.connect(self._received_usage)
        self.client.partial.connect(self._receive_partial)
        self.client.progress.connect(self._progress)
        self.client.tools_requested.connect(self._tool_requested)
        self.pending: _Request | None = None
        self.draft: Reply | None = None
        self.draft_request: _Request | None = None
        self.history: list[ConversationTurn] = []
        self._stream_bubble: _ChatBubble | None = None
        self._stream_text = ""
        self._stream_timer = QTimer(self, singleShot=True, interval=40)
        self._stream_timer.timeout.connect(self._show_partial)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(9)
        header = QHBoxLayout()
        self.service_label = ElidedLabel()
        self.service_label.setTextFormat(Qt.TextFormat.PlainText)
        self.service_label.setText("AI 助手")
        self.service_label.setObjectName("assistantService")
        self.service_label.setMargin(6)
        self.service_label.setFixedHeight(25)
        header.addWidget(self.service_label, 1)
        self.cache_label = QLabel()
        self.cache_label.setObjectName("assistantCache")
        self.cache_label.hide()
        header.addWidget(self.cache_label)
        self.settings_button = QPushButton("设置")
        self.settings_button.setToolTip("AI 助手设置")
        self.settings_button.clicked.connect(self._settings)
        header.addWidget(self.settings_button)
        layout.addLayout(header)

        self.selection_label = ElidedLabel()
        self.selection_label.setObjectName("assistantSelection")
        self.selection_label.setText("时间轴未选中片段")
        layout.addWidget(self.selection_label)
        self.chat = _ChatLog()
        layout.addWidget(self.chat, 3)
        self.example = QPushButton("试一试  ·  汽车底盘四场景")
        self.example.setToolTip("填入示例要求，编辑后再发送")
        self.example.clicked.connect(self._example)
        layout.addWidget(self.example)
        self.activity = _Activity()
        self.activity.take.clicked.connect(self._take_checked)
        layout.addWidget(self.activity)
        self.notice = QFrame()
        self.notice.setObjectName("assistantDraft")
        permission = QVBoxLayout(self.notice)
        self.notice_title = QLabel()
        self.notice_title.setTextFormat(Qt.TextFormat.PlainText)
        self.notice_title.setWordWrap(True)
        self.notice_title.setObjectName("assistantDraftTitle")
        permission.addWidget(self.notice_title)
        self.notice_detail = QPlainTextEdit()
        self.notice_detail.setReadOnly(True)
        self.notice_detail.setFixedHeight(130)
        self.notice_detail.setAccessibleName("发送的工程摘要范围")
        permission.addWidget(self.notice_detail)
        notice_actions = QHBoxLayout()
        self.notice_cancel = QPushButton("取消")
        self.notice_cancel.clicked.connect(self._hide_notice)
        self.notice_confirm = QPushButton("同意并发送")
        self.notice_confirm.setProperty("role", "primary")
        self.notice_confirm.clicked.connect(self._agree)
        notice_actions.addWidget(self.notice_cancel)
        notice_actions.addWidget(self.notice_confirm)
        permission.addLayout(notice_actions)
        self.notice.hide()
        layout.addWidget(self.notice)

        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.card = QFrame()
        self.card.setObjectName("assistantDraft")
        card = QVBoxLayout(self.card)
        card.setContentsMargins(9, 8, 9, 9)
        self.draft_title = QLabel()
        self.draft_title.setObjectName("assistantDraftTitle")
        self.draft_title.setWordWrap(True)
        self.draft_title.setTextFormat(Qt.TextFormat.PlainText)
        card.addWidget(self.draft_title)
        self.changes = QListWidget()
        self.changes.setObjectName("assistantChanges")
        self.changes.setWordWrap(True)
        self.changes.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.changes.setAccessibleName("待应用的灯效修改")
        card.addWidget(self.changes, 1)
        draft_actions = QHBoxLayout()
        self.preview_button = QPushButton("预览草稿")
        self.preview_button.clicked.connect(self._preview)
        self.discard_button = QPushButton("丢弃")
        self.discard_button.clicked.connect(self._discard_draft)
        self.apply_button = QPushButton("应用")
        self.apply_button.setProperty("role", "primary")
        self.apply_button.clicked.connect(self._apply)
        for button in (self.preview_button, self.discard_button, self.apply_button):
            draft_actions.addWidget(button)
        card.addLayout(draft_actions)
        layout.addWidget(self.card)

        self.prompt = _AssistantPrompt()
        self.prompt.setObjectName("assistantPrompt")
        self.prompt.setMaximumHeight(82)
        self.prompt.setPlaceholderText("描述想调整的灯效…")
        self.prompt.setAccessibleName("向 AI 助手发送消息")
        self.prompt.setAccessibleDescription("Enter 发送，Shift+Enter 换行")
        self.prompt.submitted.connect(self._send)
        self.prompt.textChanged.connect(lambda: self.example.setEnabled(not self.prompt.toPlainText()))
        layout.addWidget(self.prompt)
        controls = QHBoxLayout()
        keys = QLabel("Enter 发送 · Shift+Enter 换行")
        keys.setObjectName("assistantKeys")
        controls.addWidget(keys, 1)
        self.cancel_button = QPushButton("取消请求")
        self.cancel_button.clicked.connect(self._cancel_request)
        self.send_button = QPushButton("发送")
        self.send_button.setProperty("role", "primary")
        self.send_button.setToolTip("发送（Enter）")
        self.send_button.clicked.connect(self._send)
        controls.addWidget(self.cancel_button)
        controls.addWidget(self.send_button)
        layout.addLayout(controls)
        self._show_state()
        self._show_provider()

    @property
    def config_path(self) -> Path:
        return Path(self.settings.value("ai/config_path", str(DEFAULT_CONFIG_PATH), type=str))

    def _load_provider(self) -> AIProvider:
        config = load_ai_config(self.config_path)
        provider = config.select(self.settings.value("ai/provider_id", "", type=str))
        if self.provider is not None and provider != self.provider:
            unsent = self.prompt.toPlainText()
            self.invalidate(clear_chat=True)
            self.prompt.setPlainText(unsent)
        self.provider = provider
        self.service_label.setText(provider.name)
        detail = f"{provider.name} · {provider.model}"
        if provider.is_codex:
            detail += f" · {provider.reasoning_effort}"
        self.service_label.setToolTip(detail)
        return provider

    def _settings(self):
        self._show_provider()
        # Re-read the file when the dialog opens, including edits made in an external text editor.
        selected = self.provider.id if self.provider is not None else self.settings.value("ai/provider_id", "", type=str)
        dialog = AISettings(self.config_path, selected, self)
        dialog.quick_draft.setChecked(self.settings.value("ai/quick_draft", False, type=bool))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.settings.setValue("ai/quick_draft", dialog.quick_draft.isChecked())
            self.settings.setValue("ai/config_path", str(dialog.path))
            self.settings.setValue("ai/provider_id", dialog.selected_id)
            if self._show_provider():
                self.status.setText("AI 助手设置已保存。")
        dialog.deleteLater()

    def _show_provider(self):
        try:
            self._load_provider()
        except ValueError as error:
            self.status.setText(str(error))
            return False
        return True

    def _notice(self) -> bool:
        provider = self.provider
        notice_key = f"ai/effect_program_notice/{provider.credential_target}"
        if self.settings.value(notice_key, False, type=bool):
            return True
        destination = ("通过本机 Codex CLI 发给 OpenAI。" if provider.is_codex
                       else f"发给 {provider.name}。\n{provider.endpoint}")
        text = (
            f"继续后，编辑器会将你输入的消息、当前对话和编排摘要{destination}"
            "\n\n摘要包含节目列表、节目名称、时长、帧率、当前时间轴、所选片段参数，以及分组和素材库信息。"
            "助手可按需查询本工程其他节目的片段名称、时段、灯效参数和素材引用，也可查询灯位统计和检查草稿。"
            "布灯及配置设备时还会提供选区统计、网格间距、播放器名称和编号，以及端口配置和已分配灯数。"
            "定位或移动时，助手可按需查询当前选区的外接坐标。逐灯坐标表、逐灯接线、媒体文件和本地路径不会随摘要发送。"
            "编辑工程灯效时，助手可按需读取对应的效果程序和可调参数。"
        )
        self.notice_title.setText(f"允许向 {provider.name} 发送工程摘要？\n此选择将对该服务生效。")
        self.notice_detail.setPlainText(text)
        self._notice_key = notice_key
        self.notice.show()
        self._show_state()
        return False

    def _hide_notice(self):
        self.notice.hide()
        self._show_state()

    def _agree(self):
        if self.notice.isHidden():
            return
        # Consent is scoped to the destination displayed. _send reloads the profile and checks again.
        self.settings.setValue(self._notice_key, True)
        self._hide_notice()
        self._send()

    def _send(self):
        text = self.prompt.toPlainText().strip()
        if self.pending or not text or not self.notice.isHidden():
            return
        if len(text) > MAX_PROMPT_LENGTH:
            self.status.setText(f"请将消息缩短至 {MAX_PROMPT_LENGTH:,} 字符以内。")
            return
        if self.window.job is not None:
            self.status.setText("请等待当前文件操作完成，消息已保留。")
            return
        try:
            provider = self._load_provider()
            key = provider_key(provider)
        except (ValueError, OSError) as error:
            self.status.setText(str(error))
            return
        if provider.requires_key and not key:
            self.status.setText("请先在 AI 助手设置中填写所选服务的 API Key。")
            self._settings()
            return
        if not self._notice():
            return
        token = self.window.ai_document_state()
        context = self.window.ai_edit_context()
        try:
            messages = build_messages(context, text, self.history, active_draft=self._active_draft(token, context))
            options = {"tool_handler": self._codex_tool} if provider.is_codex else {}
            self.client.request(provider, key, messages, tools=EDITOR_TOOLS, **options)
        except (ValueError, RuntimeError) as error:
            self.status.setText(str(error))
            return
        if self.draft_request and not self._same_selection(self.draft_request.context, context):
            self.draft = self.draft_request = None
            self.window.end_ai_preview()
        self.pending = _Request(context, provider, token, text, messages[-1]["content"], messages, messages)
        self.prompt.clear()
        self.chat.add_message(text, own=True)
        self.status.clear()
        self.activity.start(provider.name)
        self._show_state()

    def _example(self):
        if not self.prompt.toPlainText():
            self.prompt.setPlainText("用底盘模板做四种能量流灯效。四块轮屏平铺，连接发动机、电池包和后驱电机。生成纯电、混动、燃油、动能回收四个节目。")
            self.prompt.setFocus()

    def _progress(self, text):
        if self.pending is not None:
            self.activity.stage(text, None if self.pending.tool_rounds else "工程尚未修改 · 可随时取消")

    def _take_checked(self):
        pending = self.pending
        if pending is None or pending.checked_plan is None:
            return
        self.client.cancel()
        self._received(pending.checked_plan, from_check=True)

    def _active_draft(self, token, context):
        request = self.draft_request
        if self.draft is None or request.token != token or not self._same_selection(request.context, context):
            return None
        return self.draft.proposal, request.user_message

    @staticmethod
    def _same_selection(previous, current):
        return (previous.selected == current.selected and previous.layout_selection == current.layout_selection
                and previous.selected_player == current.selected_player)

    def _selection_text(self):
        clips = self.window.ai_selected_clips()
        if not clips:
            return "当前时间轴未选中片段。"
        lines = []
        for clip in clips[:8]:
            kind = "视频" if clip.kind == "video" else "灯效"
            groups = "、".join(map(group_label, clip.target_groups)) or "全部灯位"
            lines.append(f"「{clip.name}」· {kind} · {groups}")
        if len(clips) > 8:
            lines.append(f"另有 {len(clips) - 8} 个片段")
        return f"已选中 {len(clips)} 个片段。\n" + "\n".join(lines)

    def refresh_selection(self):
        project = self.window.project
        self.example.setVisible(not (self.pending or self.draft or self.chat.bubbles or project.layout.points
                                     or project.layout.players or project.layout.fixtures or project.assets
                                     or project.presets or len(project.programs) != 1 or project.programs[0].clips))
        if self.window.ai_in_players:
            players = self.window.project.layout.players
            row = self.window.ai_player_row()
            self.selection_label.setText(f"已选 · {players[row].name}" if 0 <= row < len(players) else "未选中播放器")
            self.selection_label.setToolTip("")
            self.prompt.setPlaceholderText("描述要添加的播放器、端口容量或色序…")
            return
        if self.window.ai_in_layout:
            count = len(self.window.layout_editor.canvas.selection)
            self.selection_label.setText(f"已选中 {count:,} 颗灯珠" if count else "布灯图未选中灯珠")
            self.selection_label.setToolTip("")
            self.prompt.setPlaceholderText("描述要添加的灯屏、分组或配址…")
            return
        self.prompt.setPlaceholderText("描述想做的灯效或修改…")
        clips = self.window.ai_selected_clips()
        heading = "预览前选中" if self.window.ai_previewing else "已选"
        if len(clips) == 1:
            kind = "视频" if clips[0].kind == "video" else "灯效"
            text = f"{heading}{kind} · {clips[0].name}"
        elif clips:
            video_count = sum(clip.kind == "video" for clip in clips)
            text = f"{heading} {len(clips)} 个片段 · {video_count} 个视频"
        else:
            text = "时间轴未选中片段"
        self.selection_label.setText(text)
        self.selection_label.setToolTip(self._selection_text() if clips else "")

    def _received_usage(self, usage: TokenUsage | None):
        self.cache_label.setVisible(usage is not None)
        if usage is None:
            return
        percent = usage.cached_tokens / max(1, usage.input_tokens)
        self.cache_label.setText(f"缓存 {percent:.0%}")
        self.cache_label.setToolTip(f"本次输入 {usage.input_tokens:,} token，缓存命中 {usage.cached_tokens:,}，"
                                    f"未命中 {usage.input_tokens - usage.cached_tokens:,}，输出 {usage.output_tokens:,}。")

    def _receive_partial(self, text):
        if self.pending is None or self.pending.token != self.window.ai_document_state():
            return
        self._stream_text = text
        if not self._stream_timer.isActive():
            self._stream_timer.start()

    def _show_partial(self):
        if not self._stream_text or self.pending is None:
            return
        if self._stream_bubble is None:
            self._stream_bubble = self.chat.add_message(self._stream_text)
            self._progress("正在接收回复")
        else:
            self.chat.update_message(self._stream_bubble, self._stream_text)

    def _finish_stream(self, text=None):
        self._stream_timer.stop()
        self._stream_text = ""
        bubble, self._stream_bubble = self._stream_bubble, None
        if bubble is not None:
            if text is None:
                self.chat.remove_message(bubble)
            else:
                self.chat.update_message(bubble, text)
        elif text is not None:
            self.chat.add_message(text)

    def _received(self, result, *, from_check=False):
        pending, self.pending = self.pending, None
        if pending is None:
            return
        if pending.token != self.window.ai_document_state():
            self._finish_stream()
            self.invalidate("工程状态已变化，请重新生成。")
            self.status.setText("工程状态已变化，请重新生成。")
            return
        try:
            reply = validate_reply(result, pending.context)
        except PlanError as error:
            self._finish_stream()
            if not self._repair(pending, result, error):
                self._failed(str(error))
            return
        self._finish_stream(reply.message)
        finished = reply.proposal or {"mode": "message", "message": reply.message}
        # Preserve the provider's actual final string when it is the retained result, including its whitespace.
        raw = self.client.response_text if not from_check and (reply.proposal is not None or result == finished) else ""
        self.history.append(ConversationTurn(pending.user_message, raw or compact_json(finished),
                                             pending.text, reply.message))
        del self.history[:-MAX_HISTORY_TURNS]
        if reply.program is not None or reply.command is not None or reply.presets is not None:
            showing = self.window.ai_draft_previewing
            self.draft, self.draft_request = reply, pending
            self._fill_card()
            if showing:
                if reply.program is not None or reply.effect_preview is not None:
                    self.window.preview_ai_draft(reply)
                else:
                    self.window.end_ai_preview()
            self.status.setText("已采用最近一次通过本机校验的草稿。" if from_check else "草稿已通过检查。")
        else:
            self.status.clear()
        self._show_state()

    def _tool_requested(self, turn: ToolTurn):
        pending = self.pending
        self._finish_stream()
        if pending is None:
            return
        if pending.token != self.window.ai_document_state():
            self.invalidate("工程状态已变化，请重新生成。")
            return
        if pending.tool_rounds >= 4:
            self._failed("助手已达到本轮工具调用上限，请缩小任务范围。")
            return
        messages = [*pending.messages, turn.message]
        calls = turn.message["tool_calls"]
        summaries = list(pending.tool_results)
        checked = pending.checked_plan
        accepted = False
        for call in calls:
            function = call["function"]
            name = function["name"]
            arguments = function["arguments"]
            result = self._editor_tool(pending, name, arguments)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": compact_json(result)})
            summaries.append({"tool": name, "result": result})
            if name == "check_draft":
                accepted = bool(result.get("ok") and result.get("previewable"))
                checked = parse_json(arguments)["plan"] if accepted else None
        rounds = pending.tool_rounds + 1
        pending = replace(pending, messages=messages, tool_rounds=rounds,
                          tool_results=tuple(summaries[-8:]), checked_plan=checked)
        self.pending = pending
        self._show_tool_status({call["function"]["name"] for call in calls})
        if accepted and self.settings.value("ai/quick_draft", False, type=bool):
            self._take_checked()
            return
        if accepted or rounds >= 4:
            final = self._final_messages(pending, "请结合本机检查结果，完成用户要求并返回一个完整的 JSON 对象。")
            self._request_final(pending, final, "正在整理最终草稿…")
            return
        try:
            self.client.request(pending.provider, provider_key(pending.provider), messages, tools=EDITOR_TOOLS)
        except (OSError, ValueError, RuntimeError) as error:
            self._failed(str(error))
            return

    @staticmethod
    def _editor_tool(pending, name, arguments):
        if len(arguments) > 32_000:
            return {"ok": False, "error": "工具参数过大。"}
        return run_editor_tool(name, arguments, pending.context)

    def _codex_tool(self, name, arguments):
        pending = self.pending
        if pending is None or not pending.provider.is_codex:
            return {"ok": False, "error": "没有正在处理的灯效请求。"}
        if pending.token != self.window.ai_document_state():
            self.invalidate("工程状态已变化，请重新生成。")
            return {"ok": False, "error": "工程状态已变化。"}
        if pending.tool_rounds >= 24:
            return {"ok": False, "error": "本轮工具调用已达上限，请根据已有结果完成方案。"}
        result = self._editor_tool(pending, name, arguments)
        checked = pending.checked_plan
        if name == "check_draft":
            checked = parse_json(arguments)["plan"] if result.get("ok") and result.get("previewable") else None
        results = (*pending.tool_results, {"tool": name, "result": result})
        self.pending = replace(pending, tool_rounds=pending.tool_rounds + 1,
                               checked_plan=checked, tool_results=results[-8:])
        self._show_tool_status({name})
        if checked is not None and name == "check_draft" and self.settings.value("ai/quick_draft", False, type=bool):
            # Let the JSON-RPC handler finish before shutting down its process.
            QTimer.singleShot(0, lambda request=self.pending: self._take_checked() if self.pending is request else None)
        return result

    def _show_tool_status(self, names: set[str]):
        pending = self.pending
        self.activity.take.setVisible(pending.checked_plan is not None)
        result = pending.tool_results[-1]["result"]
        if "check_draft" in names:
            result = next(item["result"] for item in reversed(pending.tool_results) if item["tool"] == "check_draft")
            if not result.get("ok"):
                self.activity.stage("正在修正草稿", "本机校验发现问题，已反馈给助手")
            else:
                note = "本机校验通过"
                if "pixels" in result:
                    note += f' · {result["pixels"]:,} 颗灯'
                self.activity.stage("正在整理最终方案", note)
        elif result.get("ok") is False:
            self.activity.stage("正在调整查询", "查询未成功，已反馈给助手")
        elif "inspect_effect" in names:
            self.activity.stage("正在编排灯效", "已查询工程灯效程序")
        elif "inspect_programs" in names:
            self.activity.stage("正在编排节目", "已查询节目时间轴")
        else:
            self.activity.stage("正在根据布灯编排", "已查询本机灯位")

    @staticmethod
    def _final_messages(pending, instruction, **details):
        context = {"instruction": "本轮工具查询已结束，请直接交付方案，不要输出工具调用。 " + instruction, **details}
        if pending.tool_results:
            context["tool_results"] = pending.tool_results
        if pending.checked_plan is not None:
            context["locally_checked_draft"] = pending.checked_plan
            context["instruction"] += " 校验通过的草稿若已满足用户要求，直接原样返回。"
        return [*pending.base_messages, {"role": "user", "content": compact_json(context)}]

    def _request_final(self, pending, messages, status, *, repair=False) -> bool:
        try:
            self.client.request(pending.provider, provider_key(pending.provider), messages)
        except (OSError, ValueError, RuntimeError):
            self.pending = pending
            if pending.checked_plan is not None:
                self._received(pending.checked_plan, from_check=True)
                return True
            self.pending = None
            if not repair:
                self._failed("无法请求最终方案，请检查连接后重试。")
            return False
        self.pending = replace(pending, repaired=pending.repaired or repair, messages=messages)
        self.activity.stage(status, "正在重试 · 无需重新发送" if repair else None)
        self._show_state()
        return True

    def _repair(self, pending, result, error) -> bool:
        if pending.repaired:
            return False
        details = {"editor_error": str(error)}
        try:
            if len(compact_json(result)) <= 12_000:
                details["rejected_draft"] = result
        except (ValueError, RecursionError):
            pass
        messages = self._final_messages(pending, "请按原要求修正整份方案，只返回一个完整的 JSON 对象。", **details)
        return self._request_final(pending, messages, "正在根据编辑器的检查结果修正方案…", repair=True)

    def _failed(self, error):
        self._finish_stream()
        pending = self.pending
        if pending and self.client.retryable_failure:
            if pending.token != self.window.ai_document_state():
                self.invalidate("工程状态已变化，请重新生成。")
                return
            if pending.checked_plan is not None:
                self._received(pending.checked_plan, from_check=True)
                return
            retry = self._final_messages(pending, "上次未收到完整 JSON。请按原要求重答，只返回一个 JSON 对象。")
            if not pending.repaired and self._request_final(pending, retry, "正在重新获取完整方案…", repair=True):
                return
        self.pending = None
        self.status.clear()
        self.chat.add_message(f"未生成可应用的草稿。{error}")
        self._show_state()

    def _cancel_request(self):
        if self.pending is None:
            return
        self.client.cancel()
        self.pending = None
        self._finish_stream()
        self.status.setText("已取消请求。")
        self._show_state()

    def invalidate(self, reason="", *, clear_chat=False):
        if not self.notice.isHidden():
            self._hide_notice()
        active = self.pending is not None or self.draft is not None
        if not (active or self.history or clear_chat or self.window.ai_draft_previewing):
            return
        self.client.cancel()
        self.pending = self.draft = self.draft_request = None
        self._finish_stream()
        if clear_chat:
            self.history.clear()
            self.chat.clear()
            self.prompt.clear()
            self.status.clear()
            self.cache_label.hide()
        else:
            self.history = [turn.as_dialogue() for turn in self.history]
            if active:
                self.status.setText(reason)
        self.window.end_ai_preview()
        self._show_state()

    def _discard_draft(self):
        self.window.end_ai_preview()
        self.draft = self.draft_request = None
        self.history = [turn.as_dialogue() for turn in self.history]
        self.status.setText("已丢弃草稿。")
        self._show_state()

    def _fill_card(self):
        draft = self.draft
        action = "新节目" if draft.new_program else "当前节目"
        program = draft.program
        if draft.starter_programs:
            self.draft_title.setText(f"{draft.starter_name} · {len(draft.starter_programs)} 个节目\n"
                                     f"{len(draft.layout.points):,} 颗灯 · {len(draft.presets)} 个自定义灯效")
        elif draft.command is not None:
            self.draft_title.setText("编辑器操作")
        elif program is None:
            self.draft_title.setText(f"工程灯效草稿 · {len(draft.changes)} 项改动")
        elif draft.layout is not None and not (draft.new_program or draft.proposal.get("program")
                                            or draft.proposal.get("operations")):
            self.draft_title.setText(f"布灯草稿 · {len(draft.layout.points):,} 颗灯位\n{len(draft.changes)} 项改动")
        else:
            if draft.layout is not None:
                action = f"布灯及{action}"
            self.draft_title.setText(f"{action} · {program.name}\n"
                                     f"{program.fps} fps · {program.duration_ms / 1000:g} 秒 · {len(draft.changes)} 项改动")
        self.changes.clear()
        self.changes.addItems(draft.changes)
        rows_height = sum(self.changes.sizeHintForRow(row) for row in range(self.changes.count()))
        self.changes.setFixedHeight(min(156, max(64, rows_height + 8)))

    def _show_state(self):
        busy = self.pending is not None
        consenting = not self.notice.isHidden()
        if not busy:
            self.activity.stop()
        if busy or self.chat.bubbles:
            self.example.hide()
        self.status.setVisible(not busy)
        self.send_button.setEnabled(not busy and not consenting)
        self.settings_button.setEnabled(not busy and not consenting)
        self.cancel_button.setVisible(busy)
        self.card.setVisible(self.draft is not None and not busy and not consenting)
        is_command = self.draft is not None and self.draft.command is not None
        self.preview_button.setVisible(self.draft is not None and
                                       (self.draft.program is not None or self.draft.effect_preview is not None))
        self.apply_button.setText("执行" if is_command else "应用")
        self.preview_button.setText("退出预览" if self.window.ai_draft_previewing else "预览草稿")
        self.apply_button.setEnabled(not busy)
        self.discard_button.setEnabled(not busy)

    def preview_ended(self):
        self.refresh_selection()
        self._show_state()

    def _valid_draft(self) -> bool:
        if self.window.job is not None:
            self.status.setText("请等待当前文件操作完成。")
            return False
        if self.draft_request and self.draft_request.token == self.window.ai_document_state():
            if self.draft.program is None:
                return True
            missing = self.window.ai_missing_video(self.draft.program)
            if missing is not None:
                self.status.setText(f"找不到素材「{missing}」。请重新定位视频后再生成。")
                return False
            return True
        self.invalidate("工程状态已变化，请重新生成。")
        return False

    def _preview(self):
        if self.window.ai_draft_previewing:
            self.window.end_ai_preview()
        elif self._valid_draft():
            self.window.preview_ai_draft(self.draft)
        self._show_state()

    def _apply(self):
        if self.pending or not self._valid_draft():
            return
        draft = self.draft
        self.draft = self.draft_request = None
        self.window.end_ai_preview()
        if draft.command is not None:
            self.status.setText("已打开编辑器操作。")
            self._show_state()
            if not self.window.ai_run_command(draft.command, draft.command_argument):
                self.status.setText("当前无法执行该编辑器操作。")
            return
        self.window.apply_ai_program(draft)
        self.status.setText("已应用。可在「编辑」菜单中一次撤销。")
        self._show_state()
