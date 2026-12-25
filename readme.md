# Edge-TTS 文字轉語音工具

這是一個基於 Python、`edge-tts` 與 `PyQt6` 開發的深色模式桌面圖形介面工具，支援**單人文字轉語音**與**雙人對話自動切換男女聲合併輸出**，並可自由調整語速、音量與音調。本工具由許元洧維護。

## 功能特色

* **單人文字轉語音**：支援繁體中文（台灣）與多種美式／英式英文 Neural 語音模型。
* **雙人對話轉語音**：自動辨識每行開頭的 `角色名稱: 台詞`（支援全形與半形冒號），切換對應角色聲音並直接合併成單一 MP3 檔案。
* **參數即時調整**：支援滑桿調整語速（`-50%` ~ `+50%`）、音量（`-50%` ~ `+50%`）與音調（`-30Hz` ~ `+30Hz`）。
* **穩定性優化**：內建背景執行緒（`QThread`）避免介面卡頓，並在雙人對話模式下加入請求間隔與自動重試機制，降低遇到 `1006` 斷線錯誤的機率。
* **響應式深色介面**：視窗寬度小於 `700px` 時，左側導覽列會自動收合為頂部「選單」按鈕。

## 雙人對話範例文字

在「雙人對話轉語音」分頁中，可直接複製並貼上以下範例進行測試（預設角色 1 為 `Leo`，角色 2 為 `Mia`）：

```text
Leo: We want to buy three new computers for our office. Did the boss agree?
Mia: Not yet. He has to talk to the bean counter first.
Leo: Oh, no! Mr. Lin is so strict with money. He checks every single dollar we spend!
Mia: I know. Let's hope he approves our budget this time.
Leo: Question. What does 'bean counter' mean? A. Kitchen helper. B. Penny-pinching accountant. C. Farmer.
```

效果可見dialogue.mp3

> **格式說明**：每行開頭的角色名稱（如 `Leo:`、`Mia:`）需與介面下方設定的「角色 1」與「角色 2」名稱一致，程式才能正確分配對應的語音模型。


## 檔案下載
請至Releases頁面下載最新版本，目前只提供Mac os14以上設備。


## 開源檔案安裝與執行

### 1. 安裝相依套件

```bash
pip install -U edge-tts PyQt6
```

### 2. 啟動程式

```bash
python3 index.py
```

### 3. 輸出位置

預設會將生成的 MP3 檔案儲存至使用者的 **`Downloads`（下載項目）** 資料夾，也可在介面中點擊「選擇位置」自訂路徑。

## 打包為 macOS 應用程式 (.app / .dmg)

```bash
# 安裝 PyInstaller
pip install pyinstaller

# 打包成帶有圖示的 .app
pyinstaller --windowed --onedir --name "EdgeTTS" --icon "app.icns" index.py

# 建立 DMG 安裝檔
mkdir -p dmg_temp
cp -R dist/EdgeTTS.app dmg_temp/
ln -s /Applications dmg_temp/Applications
hdiutil create -volname "EdgeTTS" -srcfolder dmg_temp -ov -format UDZO EdgeTTS.dmg
rm -rf dmg_temp
```