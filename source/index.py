import asyncio
import re
import subprocess
import sys
from pathlib import Path

import edge_tts
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QResizeEvent
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSlider,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

# 預設語音清單：(顯示名稱, edge-tts 模型 ID)
VOICES = [
    ("英文口說 - 美式女聲 Ava (清晰親切)", "en-US-AvaMultilingualNeural"),
    ("英文口說 - 美式男聲 Andrew (自然對話)", "en-US-AndrewMultilingualNeural"),
    ("英文口說 - 美式男聲 Brian (沉穩標準)", "en-US-BrianMultilingualNeural"),
    ("英文口說 - 美式女聲 Emma (節奏明快)", "en-US-EmmaMultilingualNeural"),
    ("英文口說 - 美式女聲 Aria (穩定標準)", "en-US-AriaNeural"),
    ("英文口說 - 美式男聲 Guy (穩定標準)", "en-US-GuyNeural"),
    ("英文口說 - 英式女聲 Sonia (經典英國腔)", "en-GB-SoniaNeural"),
    ("英文口說 - 英式男聲 Ryan (正式清晰)", "en-GB-RyanNeural"),
    ("中文 - 台灣女聲 曉臻 (自然親切)", "zh-TW-HsiaoChenNeural"),
    ("中文 - 台灣男聲 雲哲 (沉穩清晰)", "zh-TW-YunJheNeural"),
    ("中文 - 台灣女聲 曉雨 (活潑輕快)", "zh-TW-HsiaoYuNeural"),
]

# 響應式斷點（視窗寬度小於此值時切換為窄版收合選單）
COMPACT_BREAKPOINT = 700


class TTSWorker(QThread):
    """背景執行緒：單人文字轉語音。"""

    finished = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(
        self,
        text: str,
        voice: str,
        output_file: str,
        rate: str,
        volume: str,
        pitch: str,
    ):
        super().__init__()
        self.text = text
        self.voice = voice
        self.output_file = output_file
        self.rate = rate
        self.volume = volume
        self.pitch = pitch

    def run(self) -> None:
        try:
            asyncio.run(self._synthesize())
            self.finished.emit(self.output_file)
        except Exception as exc:
            self.error.emit(str(exc))

    async def _synthesize(self) -> None:
        max_retries = 3
        for attempt in range(1, max_retries + 1):
            try:
                communicate = edge_tts.Communicate(
                    text=self.text,
                    voice=self.voice,
                    rate=self.rate,
                    volume=self.volume,
                    pitch=self.pitch,
                )
                await communicate.save(self.output_file)
                return
            except Exception:
                if attempt == max_retries:
                    raise
                await asyncio.sleep(1.5 * attempt)


class DialogueTTSWorker(QThread):
    """背景執行緒：雙人對話逐句合成並合併為單一 MP3（含延遲與重試）。"""

    progress = pyqtSignal(str)
    finished = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(
        self,
        dialogue: list[tuple[str, str]],
        speaker_voices: dict[str, str],
        output_file: str,
        rate: str,
        volume: str,
        pitch: str,
    ):
        super().__init__()
        self.dialogue = dialogue
        self.speaker_voices = speaker_voices
        self.output_file = output_file
        self.rate = rate
        self.volume = volume
        self.pitch = pitch

    def run(self) -> None:
        try:
            asyncio.run(self._synthesize_dialogue())
            self.finished.emit(self.output_file)
        except Exception as exc:
            self.error.emit(str(exc))

    async def _fetch_line_audio(self, text: str, voice: str, index: int, total: int, speaker: str) -> list[bytes]:
        max_retries = 3
        for attempt in range(1, max_retries + 1):
            chunks: list[bytes] = []
            try:
                if attempt == 1:
                    self.progress.emit(f"[{index}/{total}] 正在生成 {speaker} ({voice})...")
                else:
                    self.progress.emit(
                        f"[{index}/{total}] {speaker} 連線中斷，第 {attempt} 次重試..."
                    )

                communicate = edge_tts.Communicate(
                    text=text,
                    voice=voice,
                    rate=self.rate,
                    volume=self.volume,
                    pitch=self.pitch,
                )
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        chunks.append(chunk["data"])

                if not chunks:
                    raise RuntimeError("伺服器未回傳任何音訊資料。")
                return chunks
            except Exception:
                if attempt == max_retries:
                    raise
                await asyncio.sleep(1.5 * attempt)
        return []

    async def _synthesize_dialogue(self) -> None:
        output_path = Path(self.output_file)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        audio_chunks: list[bytes] = []
        total = len(self.dialogue)

        for index, (speaker, line) in enumerate(self.dialogue, start=1):
            voice = self.speaker_voices.get(speaker)
            if not voice:
                raise ValueError(f"找不到角色 '{speaker}' 對應的語音模型。")

            line_chunks = await self._fetch_line_audio(
                text=line.strip(),
                voice=voice,
                index=index,
                total=total,
                speaker=speaker,
            )
            audio_chunks.extend(line_chunks)

            # 避免連續請求過快觸發限流
            if index < total:
                await asyncio.sleep(0.6)

        with open(output_path, "wb") as f:
            for data in audio_chunks:
                f.write(data)


class TTSMainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Edge-TTS 文字轉語音工具")
        self.resize(920, 650)
        self.setMinimumSize(460, 520)

        # 預設儲存在使用者的 Downloads 資料夾，打包成 .app 後也能正確存取
        self.base_dir = Path.home() / "Downloads"
        self.last_output_path: Path | None = None
        self.last_dialogue_output_path: Path | None = None
        self.worker: TTSWorker | None = None
        self.dialogue_worker: DialogueTTSWorker | None = None
        self._is_compact = False

        self._init_ui()
        self._apply_styles()

    def _init_ui(self) -> None:
        root_widget = QWidget()
        root_layout = QHBoxLayout(root_widget)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 左側導覽列
        self.sidebar = QWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(190)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(16, 24, 16, 24)
        sidebar_layout.setSpacing(8)

        app_title = QLabel("Edge-TTS")
        app_title.setObjectName("appTitle")
        sidebar_layout.addWidget(app_title)

        self.btn_nav_tts = QPushButton("文字轉語音")
        self.btn_nav_tts.setObjectName("navButton")
        self.btn_nav_tts.setCheckable(True)
        self.btn_nav_tts.setChecked(True)
        self.btn_nav_tts.clicked.connect(lambda: self._switch_page(0))
        sidebar_layout.addWidget(self.btn_nav_tts)

        self.btn_nav_dialogue = QPushButton("雙人對話轉語音")
        self.btn_nav_dialogue.setObjectName("navButton")
        self.btn_nav_dialogue.setCheckable(True)
        self.btn_nav_dialogue.clicked.connect(lambda: self._switch_page(1))
        sidebar_layout.addWidget(self.btn_nav_dialogue)

        self.btn_nav_info = QPushButton("語音模型說明")
        self.btn_nav_info.setObjectName("navButton")
        self.btn_nav_info.setCheckable(True)
        self.btn_nav_info.clicked.connect(lambda: self._switch_page(2))
        sidebar_layout.addWidget(self.btn_nav_info)

        sidebar_layout.addStretch()

        # 右側主容器（包含窄版頂部工具列與堆疊頁面）
        right_container = QWidget()
        right_container.setObjectName("mainPage")
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # 窄版頂部列（平時隱藏，寬度小於斷點時顯示）
        self.top_bar = QWidget()
        self.top_bar.setObjectName("topBar")
        top_bar_layout = QHBoxLayout(self.top_bar)
        top_bar_layout.setContentsMargins(16, 10, 16, 10)
        top_bar_layout.setSpacing(12)

        self.btn_menu_toggle = QPushButton("選單")
        self.btn_menu_toggle.setObjectName("menuToggle")
        self.btn_menu_toggle.clicked.connect(self._toggle_sidebar)
        top_bar_layout.addWidget(self.btn_menu_toggle)

        top_title = QLabel("Edge-TTS")
        top_title.setObjectName("topBarTitle")
        top_bar_layout.addWidget(top_title)
        top_bar_layout.addStretch()

        self.top_bar.setVisible(False)
        right_layout.addWidget(self.top_bar)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_tts_page())
        self.stack.addWidget(self._build_dialogue_page())
        self.stack.addWidget(self._build_info_page())
        right_layout.addWidget(self.stack, 1)

        root_layout.addWidget(self.sidebar)
        root_layout.addWidget(right_container, 1)
        self.setCentralWidget(root_widget)

    def _build_tts_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("mainPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        heading = QLabel("文字轉語音")
        heading.setObjectName("pageHeading")
        layout.addWidget(heading)

        # 文字輸入區
        text_label = QLabel("輸入文字內容")
        text_label.setObjectName("fieldLabel")
        layout.addWidget(text_label)

        self.text_edit = QTextEdit()
        self.text_edit.setPlaceholderText("在此貼上或輸入要轉換成語音的英文或中文文字...")
        layout.addWidget(self.text_edit, 1)

        # 語音模型選擇
        voice_row = QHBoxLayout()
        voice_label = QLabel("語音模型")
        voice_label.setObjectName("fieldLabel")
        voice_label.setFixedWidth(72)
        self.voice_combo = QComboBox()
        for display_name, voice_id in VOICES:
            self.voice_combo.addItem(display_name, voice_id)
        voice_row.addWidget(voice_label)
        voice_row.addWidget(self.voice_combo, 1)
        layout.addLayout(voice_row)

        # 語速滑桿
        rate_row = QHBoxLayout()
        rate_label = QLabel("語速")
        rate_label.setObjectName("fieldLabel")
        rate_label.setFixedWidth(72)
        self.rate_slider = QSlider(Qt.Orientation.Horizontal)
        self.rate_slider.setRange(-50, 50)
        self.rate_slider.setValue(-10)
        self.rate_value_label = QLabel("-10%")
        self.rate_value_label.setObjectName("valueLabel")
        self.rate_value_label.setFixedWidth(52)
        self.rate_slider.valueChanged.connect(
            lambda v: self.rate_value_label.setText(f"{v:+d}%")
        )
        rate_row.addWidget(rate_label)
        rate_row.addWidget(self.rate_slider, 1)
        rate_row.addWidget(self.rate_value_label)
        layout.addLayout(rate_row)

        # 音量滑桿
        volume_row = QHBoxLayout()
        volume_label = QLabel("音量")
        volume_label.setObjectName("fieldLabel")
        volume_label.setFixedWidth(72)
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(-50, 50)
        self.volume_slider.setValue(0)
        self.volume_value_label = QLabel("+0%")
        self.volume_value_label.setObjectName("valueLabel")
        self.volume_value_label.setFixedWidth(52)
        self.volume_slider.valueChanged.connect(
            lambda v: self.volume_value_label.setText(f"{v:+d}%")
        )
        volume_row.addWidget(volume_label)
        volume_row.addWidget(self.volume_slider, 1)
        volume_row.addWidget(self.volume_value_label)
        layout.addLayout(volume_row)

        # 音調滑桿
        pitch_row = QHBoxLayout()
        pitch_label = QLabel("音調")
        pitch_label.setObjectName("fieldLabel")
        pitch_label.setFixedWidth(72)
        self.pitch_slider = QSlider(Qt.Orientation.Horizontal)
        self.pitch_slider.setRange(-30, 30)
        self.pitch_slider.setValue(0)
        self.pitch_value_label = QLabel("+0Hz")
        self.pitch_value_label.setObjectName("valueLabel")
        self.pitch_value_label.setFixedWidth(52)
        self.pitch_slider.valueChanged.connect(
            lambda v: self.pitch_value_label.setText(f"{v:+d}Hz")
        )
        pitch_row.addWidget(pitch_label)
        pitch_row.addWidget(self.pitch_slider, 1)
        pitch_row.addWidget(self.pitch_value_label)
        layout.addLayout(pitch_row)

        # 輸出路徑
        path_row = QHBoxLayout()
        path_label = QLabel("輸出檔案")
        path_label.setObjectName("fieldLabel")
        path_label.setFixedWidth(72)
        self.output_input = QLineEdit(str(self.base_dir / "output.mp3"))
        btn_browse = QPushButton("選擇位置")
        btn_browse.setObjectName("secondaryButton")
        btn_browse.clicked.connect(lambda: self._choose_output_file(self.output_input, "output.mp3"))
        path_row.addWidget(path_label)
        path_row.addWidget(self.output_input, 1)
        path_row.addWidget(btn_browse)
        layout.addLayout(path_row)

        # 操作按鈕列
        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        self.btn_generate = QPushButton("開始生成 MP3")
        self.btn_generate.setObjectName("primaryButton")
        self.btn_generate.clicked.connect(self._start_generation)

        self.btn_play = QPushButton("播放檔案")
        self.btn_play.setObjectName("secondaryButton")
        self.btn_play.setEnabled(False)
        self.btn_play.clicked.connect(lambda: self._open_audio_file(self.last_output_path))

        self.btn_open_folder = QPushButton("開啟資料夾")
        self.btn_open_folder.setObjectName("secondaryButton")
        self.btn_open_folder.clicked.connect(lambda: self._open_output_folder(self.output_input))

        action_row.addWidget(self.btn_generate)
        action_row.addWidget(self.btn_play)
        action_row.addWidget(self.btn_open_folder)
        action_row.addStretch()
        layout.addLayout(action_row)

        # 狀態列文字
        self.status_label = QLabel("就緒")
        self.status_label.setObjectName("statusLabel")
        layout.addWidget(self.status_label)

        return page

    def _build_dialogue_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("mainPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)

        heading = QLabel("雙人對話轉語音")
        heading.setObjectName("pageHeading")
        layout.addWidget(heading)

        # 對話內容輸入區
        dialogue_label = QLabel("對話內容（每行格式：角色名稱: 台詞）")
        dialogue_label.setObjectName("fieldLabel")
        layout.addWidget(dialogue_label)

        self.dialogue_edit = QTextEdit()
        self.dialogue_edit.setPlaceholderText(
            "範例格式：\n"
            "Leo: We want to buy three new computers for our office. Did the boss agree?\n"
            "Mia: Not yet. He has to talk to the bean counter first."
        )
        layout.addWidget(self.dialogue_edit, 1)

        # 角色 1 設定
        speaker1_row = QHBoxLayout()
        s1_label = QLabel("角色 1")
        s1_label.setObjectName("fieldLabel")
        s1_label.setFixedWidth(72)
        self.speaker1_name = QLineEdit("Leo")
        self.speaker1_name.setFixedWidth(100)
        self.speaker1_voice = QComboBox()
        for display_name, voice_id in VOICES:
            self.speaker1_voice.addItem(display_name, voice_id)
        self.speaker1_voice.setCurrentIndex(1)  # 預設美式男聲 Andrew
        speaker1_row.addWidget(s1_label)
        speaker1_row.addWidget(self.speaker1_name)
        speaker1_row.addWidget(self.speaker1_voice, 1)
        layout.addLayout(speaker1_row)

        # 角色 2 設定
        speaker2_row = QHBoxLayout()
        s2_label = QLabel("角色 2")
        s2_label.setObjectName("fieldLabel")
        s2_label.setFixedWidth(72)
        self.speaker2_name = QLineEdit("Mia")
        self.speaker2_name.setFixedWidth(100)
        self.speaker2_voice = QComboBox()
        for display_name, voice_id in VOICES:
            self.speaker2_voice.addItem(display_name, voice_id)
        self.speaker2_voice.setCurrentIndex(0)  # 預設美式女聲 Ava
        speaker2_row.addWidget(s2_label)
        speaker2_row.addWidget(self.speaker2_name)
        speaker2_row.addWidget(self.speaker2_voice, 1)
        layout.addLayout(speaker2_row)

        # 輸出路徑
        d_path_row = QHBoxLayout()
        d_path_label = QLabel("輸出檔案")
        d_path_label.setObjectName("fieldLabel")
        d_path_label.setFixedWidth(72)
        self.dialogue_output_input = QLineEdit(str(self.base_dir / "dialogue.mp3"))
        btn_d_browse = QPushButton("選擇位置")
        btn_d_browse.setObjectName("secondaryButton")
        btn_d_browse.clicked.connect(
            lambda: self._choose_output_file(self.dialogue_output_input, "dialogue.mp3")
        )
        d_path_row.addWidget(d_path_label)
        d_path_row.addWidget(self.dialogue_output_input, 1)
        d_path_row.addWidget(btn_d_browse)
        layout.addLayout(d_path_row)

        # 操作按鈕列
        d_action_row = QHBoxLayout()
        d_action_row.setSpacing(10)
        self.btn_dialogue_generate = QPushButton("合併生成對話 MP3")
        self.btn_dialogue_generate.setObjectName("primaryButton")
        self.btn_dialogue_generate.clicked.connect(self._start_dialogue_generation)

        self.btn_dialogue_play = QPushButton("播放檔案")
        self.btn_dialogue_play.setObjectName("secondaryButton")
        self.btn_dialogue_play.setEnabled(False)
        self.btn_dialogue_play.clicked.connect(
            lambda: self._open_audio_file(self.last_dialogue_output_path)
        )

        self.btn_dialogue_folder = QPushButton("開啟資料夾")
        self.btn_dialogue_folder.setObjectName("secondaryButton")
        self.btn_dialogue_folder.clicked.connect(
            lambda: self._open_output_folder(self.dialogue_output_input)
        )

        d_action_row.addWidget(self.btn_dialogue_generate)
        d_action_row.addWidget(self.btn_dialogue_play)
        d_action_row.addWidget(self.btn_dialogue_folder)
        d_action_row.addStretch()
        layout.addLayout(d_action_row)

        # 狀態列文字
        self.dialogue_status_label = QLabel("就緒（語速、音量、音調共用「文字轉語音」頁面設定）")
        self.dialogue_status_label.setObjectName("statusLabel")
        layout.addWidget(self.dialogue_status_label)

        return page

    def _build_info_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("mainPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        heading = QLabel("語音模型說明")
        heading.setObjectName("pageHeading")
        layout.addWidget(heading)

        info_text = QLabel(
            "英文模型推薦：\n"
            "- en-US-AvaMultilingualNeural：美式女聲，咬字清晰。\n"
            "- en-US-AndrewMultilingualNeural：美式男聲，語氣自然流暢。\n"
            "- en-US-AriaNeural / GuyNeural：美式標準男女聲（連線最穩定，遇到 1006 斷線可優先切換）。\n"
            "- en-US-BrianMultilingualNeural：美式男聲，聲音沉穩。\n"
            "- en-US-EmmaMultilingualNeural：美式女聲，節奏明快。\n"
            "- en-GB-SoniaNeural / RyanNeural：英式男女聲。\n\n"
            "中文模型推薦：\n"
            "- zh-TW-HsiaoChenNeural：台灣女聲「曉臻」，自然親切。\n"
            "- zh-TW-YunJheNeural：台灣男聲「雲哲」，沉穩清晰。\n"
            "- zh-TW-HsiaoYuNeural：台灣女聲「曉雨」，活潑輕快。\n\n"
            "雙人對話格式說明：\n"
            "每行請以「角色名稱: 台詞」（支援半形或全形冒號）開頭，"
            "程式會自動比對角色 1 與角色 2 的名稱並切換對應語音合併為單一 MP3。"
        )
        info_text.setWordWrap(True)
        info_text.setObjectName("infoBody")
        layout.addWidget(info_text)
        layout.addStretch()

        return page

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        compact = self.width() < COMPACT_BREAKPOINT
        if compact != self._is_compact:
            self._is_compact = compact
            self.top_bar.setVisible(compact)
            self.sidebar.setVisible(not compact)

    def _toggle_sidebar(self) -> None:
        self.sidebar.setVisible(not self.sidebar.isVisible())

    def _switch_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.btn_nav_tts.setChecked(index == 0)
        self.btn_nav_dialogue.setChecked(index == 1)
        self.btn_nav_info.setChecked(index == 2)
        if self._is_compact:
            self.sidebar.setVisible(False)

    def _choose_output_file(self, target_input: QLineEdit, default_name: str) -> None:
        current_path = target_input.text().strip() or str(self.base_dir / default_name)
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "選擇輸出 MP3 位置",
            current_path,
            "MP3 音訊檔案 (*.mp3)",
        )
        if file_path:
            if not file_path.lower().endswith(".mp3"):
                file_path += ".mp3"
            target_input.setText(file_path)

    def _start_generation(self) -> None:
        text = self.text_edit.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "提示", "請先輸入要轉換的文字內容。")
            return

        output_str = self.output_input.text().strip()
        if not output_str:
            QMessageBox.warning(self, "提示", "請指定輸出檔案路徑。")
            return

        output_path = Path(output_str).expanduser()
        if not output_path.is_absolute():
            output_path = self.base_dir / output_path
        output_path.parent.mkdir(parents=True, exist_ok=True)

        voice = self.voice_combo.currentData()
        rate = f"{self.rate_slider.value():+d}%"
        volume = f"{self.volume_slider.value():+d}%"
        pitch = f"{self.pitch_slider.value():+d}Hz"

        self.btn_generate.setEnabled(False)
        self.btn_play.setEnabled(False)
        self.status_label.setText(f"正在生成語音 ({voice})...")

        self.worker = TTSWorker(text, voice, str(output_path), rate, volume, pitch)
        self.worker.finished.connect(self._on_generation_finished)
        self.worker.error.connect(self._on_generation_error)
        self.worker.start()

    def _on_generation_finished(self, output_file: str) -> None:
        self.last_output_path = Path(output_file)
        self.btn_generate.setEnabled(True)
        self.btn_play.setEnabled(True)
        self.status_label.setText(f"完成，已儲存至：{output_file}")

    def _on_generation_error(self, message: str) -> None:
        self.btn_generate.setEnabled(True)
        self.status_label.setText("生成失敗")
        QMessageBox.critical(self, "錯誤", f"生成語音時發生錯誤：\n{message}")

    def _parse_dialogue(self, raw_text: str, s1: str, s2: str) -> list[tuple[str, str]]:
        """解析每行「角色: 台詞」格式，忽略空行並回傳角色與台詞清單。"""
        parsed: list[tuple[str, str]] = []
        valid_speakers = {s1.lower(): s1, s2.lower(): s2}

        for line_num, raw_line in enumerate(raw_text.splitlines(), start=1):
            line = raw_line.strip()
            if not line:
                continue

            match = re.match(r"^([^:：]+)\s*[:：]\s*(.+)$", line)
            if not match:
                raise ValueError(f"第 {line_num} 行格式不正確（缺少冒號）：\n{line}")

            speaker_raw = match.group(1).strip()
            content = match.group(2).strip()
            speaker_key = speaker_raw.lower()

            if speaker_key not in valid_speakers:
                raise ValueError(
                    f"第 {line_num} 行的角色 '{speaker_raw}' 未在角色 1 ({s1}) 或角色 2 ({s2}) 中設定。"
                )
            parsed.append((valid_speakers[speaker_key], content))

        return parsed

    def _start_dialogue_generation(self) -> None:
        raw_text = self.dialogue_edit.toPlainText().strip()
        if not raw_text:
            QMessageBox.warning(self, "提示", "請先輸入對話內容。")
            return

        s1_name = self.speaker1_name.text().strip()
        s2_name = self.speaker2_name.text().strip()
        if not s1_name or not s2_name:
            QMessageBox.warning(self, "提示", "請填寫角色 1 與角色 2 的名稱。")
            return

        try:
            dialogue = self._parse_dialogue(raw_text, s1_name, s2_name)
        except ValueError as exc:
            QMessageBox.warning(self, "對話格式錯誤", str(exc))
            return

        if not dialogue:
            QMessageBox.warning(self, "提示", "未解析到任何有效對話。")
            return

        output_str = self.dialogue_output_input.text().strip()
        if not output_str:
            QMessageBox.warning(self, "提示", "請指定輸出檔案路徑。")
            return

        output_path = Path(output_str).expanduser()
        if not output_path.is_absolute():
            output_path = self.base_dir / output_path

        speaker_voices = {
            s1_name: self.speaker1_voice.currentData(),
            s2_name: self.speaker2_voice.currentData(),
        }
        rate = f"{self.rate_slider.value():+d}%"
        volume = f"{self.volume_slider.value():+d}%"
        pitch = f"{self.pitch_slider.value():+d}Hz"

        self.btn_dialogue_generate.setEnabled(False)
        self.btn_dialogue_play.setEnabled(False)
        self.dialogue_status_label.setText("準備生成雙人對話...")

        self.dialogue_worker = DialogueTTSWorker(
            dialogue=dialogue,
            speaker_voices=speaker_voices,
            output_file=str(output_path),
            rate=rate,
            volume=volume,
            pitch=pitch,
        )
        self.dialogue_worker.progress.connect(self.dialogue_status_label.setText)
        self.dialogue_worker.finished.connect(self._on_dialogue_finished)
        self.dialogue_worker.error.connect(self._on_dialogue_error)
        self.dialogue_worker.start()

    def _on_dialogue_finished(self, output_file: str) -> None:
        self.last_dialogue_output_path = Path(output_file)
        self.btn_dialogue_generate.setEnabled(True)
        self.btn_dialogue_play.setEnabled(True)
        self.dialogue_status_label.setText(f"完成，雙人對話已合併儲存至：{output_file}")

    def _on_dialogue_error(self, message: str) -> None:
        self.btn_dialogue_generate.setEnabled(True)
        self.dialogue_status_label.setText("生成失敗")
        QMessageBox.critical(self, "錯誤", f"生成雙人對話時發生錯誤：\n{message}")

    def _open_audio_file(self, path: Path | None) -> None:
        if path and path.exists():
            if sys.platform == "darwin":
                subprocess.run(["open", str(path)])
            elif sys.platform == "win32":
                subprocess.run(["cmd", "/c", "start", "", str(path)], shell=True)
            else:
                subprocess.run(["xdg-open", str(path)])

    def _open_output_folder(self, source_input: QLineEdit) -> None:
        output_path = Path(source_input.text().strip() or str(self.base_dir))
        folder = output_path.parent if output_path.suffix else output_path
        if folder.exists():
            if sys.platform == "darwin":
                subprocess.run(["open", str(folder)])
            elif sys.platform == "win32":
                subprocess.run(["explorer", str(folder)])
            else:
                subprocess.run(["xdg-open", str(folder)])

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget#mainPage {
                background-color: #0f172a;
                color: #e2e8f0;
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang TC", sans-serif;
            }
            QWidget#sidebar {
                background-color: #1e293b;
                border-right: 1px solid #334155;
            }
            QWidget#topBar {
                background-color: #1e293b;
                border-bottom: 1px solid #334155;
            }
            QLabel#appTitle {
                font-size: 18px;
                font-weight: 700;
                color: #f8fafc;
                margin-bottom: 12px;
            }
            QLabel#topBarTitle {
                font-size: 15px;
                font-weight: 600;
                color: #f8fafc;
            }
            QPushButton#menuToggle {
                background-color: #334155;
                color: #f1f5f9;
                border: 1px solid #475569;
                border-radius: 6px;
                padding: 5px 12px;
                font-size: 13px;
            }
            QPushButton#menuToggle:hover {
                background-color: #475569;
            }
            QPushButton#navButton {
                text-align: left;
                padding: 10px 12px;
                border: none;
                border-radius: 6px;
                background-color: transparent;
                color: #94a3b8;
                font-size: 14px;
            }
            QPushButton#navButton:hover {
                background-color: #334155;
                color: #f1f5f9;
            }
            QPushButton#navButton:checked {
                background-color: #334155;
                color: #f8fafc;
                font-weight: 600;
            }
            QLabel#pageHeading {
                font-size: 20px;
                font-weight: 600;
                color: #f8fafc;
            }
            QLabel#fieldLabel {
                font-size: 13px;
                font-weight: 500;
                color: #cbd5e1;
            }
            QLabel#valueLabel {
                font-size: 13px;
                color: #94a3b8;
                qproperty-alignment: AlignRight;
            }
            QLabel#infoBody {
                font-size: 14px;
                line-height: 1.6;
                color: #cbd5e1;
            }
            QTextEdit, QLineEdit, QComboBox {
                background-color: #1e293b;
                border: 1px solid #334155;
                border-radius: 6px;
                padding: 8px 10px;
                color: #f1f5f9;
                font-size: 14px;
                selection-background-color: #3b82f6;
            }
            QTextEdit:focus, QLineEdit:focus, QComboBox:focus {
                border: 1px solid #3b82f6;
            }
            QComboBox QAbstractItemView {
                background-color: #1e293b;
                color: #f1f5f9;
                border: 1px solid #475569;
                selection-background-color: #334155;
            }
            QSlider::groove:horizontal {
                height: 6px;
                background: #334155;
                border-radius: 3px;
            }
            QSlider::handle:horizontal {
                width: 14px;
                height: 14px;
                margin: -4px 0;
                background: #3b82f6;
                border-radius: 7px;
            }
            QSlider::handle:horizontal:hover {
                background: #60a5fa;
            }
            QPushButton#primaryButton {
                background-color: #2563eb;
                color: #ffffff;
                border: none;
                border-radius: 6px;
                padding: 9px 18px;
                font-size: 14px;
                font-weight: 500;
            }
            QPushButton#primaryButton:hover {
                background-color: #3b82f6;
            }
            QPushButton#primaryButton:disabled {
                background-color: #475569;
                color: #94a3b8;
            }
            QPushButton#secondaryButton {
                background-color: #1e293b;
                color: #e2e8f0;
                border: 1px solid #475569;
                border-radius: 6px;
                padding: 8px 14px;
                font-size: 13px;
            }
            QPushButton#secondaryButton:hover {
                background-color: #334155;
            }
            QPushButton#secondaryButton:disabled {
                color: #64748b;
                border-color: #334155;
            }
            QLabel#statusLabel {
                font-size: 12px;
                color: #94a3b8;
            }
            """
        )


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = TTSMainWindow()
    window.show()
    sys.exit(app.exec())