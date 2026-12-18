# FocusDesk — AIoT 智慧學習環境監控系統

**把環境感測、AI 活動推測、雲端通訊與圖文分析報告結合在同一個桌面工具。**

![Python](https://img.shields.io/badge/Python-3.12-3776AB)
![ESP8266](https://img.shields.io/badge/ESP8266-D1%20mini-E7352C)
![ThingSpeak](https://img.shields.io/badge/ThingSpeak-IoT-0076A8)
![Version](https://img.shields.io/badge/Desktop-V6.7-168579)
![Firmware](https://img.shields.io/badge/Firmware-V4.2-64748B)

FocusDesk is a classroom AIoT project integrating a D1 mini sensor node, laptop-based computer vision, ThingSpeak cloud communication and a desktop dashboard. It estimates activity rather than measuring attention or diagnosing posture.

## 介面預覽

![FocusDesk 桌面儀表板](screenshots/dashboard-preview.png)

> 上圖為 V6.5 版型的模擬資料測試畫面；公開程式為 V6.7，保留儀表板並新增穩定版面及圖文報告。不是實際使用者監控資料。

[下載 HTML 範例報告](examples/monitor_report_demo.html)（以瀏覽器開啟；內容為模擬資料）。

## 核心功能

| 環境監控 | AI 活動推測 | 雲端與分析 |
| --- | --- | --- |
| 光線相對亮度校正 | 筆電攝影機本機辨識 | IOT A 環境狀態 |
| 聲音數位觸發 | 頭部上下、左右方向估算 | IOT B 活動狀態與設定 |
| MQ135 原始值（有條件啟用） | 手機物件線索及持續時間判定 | 自動同步與倒數 |
| LED、IR 遙控、提示音（有條件啟用） | 個人化校正、可調靈敏度 | HTML / TXT / CSV 報告 |

## 系統架構

```mermaid
flowchart LR
    S["環境感測器"] --> D["D1 mini / ESP8266"]
    D --> O["LED / 提示音"]
    D -->|約 20 秒上傳| A["ThingSpeak IOT A"]
    A -->|約 3 秒讀取| P["Python FocusDesk"]
    C["筆電 Webcam"] --> P
    P -->|約 20 秒上傳| B["ThingSpeak IOT B"]
    B -->|約 15 秒讀取| D
    P --> R["本機 HTML / CSV 報告"]
```

**專題限制：** Arduino 與 Python 不使用 USB 序列埠交換資料；監控期間的跨裝置資料交換一律經由 ThingSpeak。USB 可用於刷寫韌體、供電或診斷。

## 快速開始

### 1. 建立兩個 ThingSpeak Channel

依 [欄位對照與系統說明](docs/system-architecture.md) 建立 IOT A 和 IOT B，各自啟用所需欄位。取得通道 ID、Read API Key、Write API Key。建議測試通道保持私人。

### 2. Python（Windows）

建議 Python 3.12，使用獨立虛擬環境。以下是公開版建議安裝組合，尚未在全新 Windows 環境完整驗證；若已有可運行的 V6.7 虛擬環境，可直接沿用。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item python\config.example.json python\config.json
```

編輯 **本機** python/config.json，分別填入：

- channel_a_id：IOT A Channel ID
- channel_a_read_key：IOT A Read API Key
- channel_b_id：IOT B Channel ID
- channel_b_read_key：IOT B Read API Key
- channel_b_write_key：IOT B Write API Key

執行：

```powershell
.\.venv\Scripts\python.exe python\smart_home_work_v6_7.py
```

選擇「開始監控」，再校正頭部方向及視需要校正亮度。首次使用手機物件辨識時，Ultralytics 可能下載 YOLO11n 權重；模型不附在本專案內。若模型無法取得，物件辨識暫不可用，頭部方向估算仍可使用。

### 3. Arduino（D1 mini / ESP8266）

- Arduino IDE 與 ESP8266 board package（板型依實際硬體選擇 D1 mini）
- ArduinoJson、IRremoteESP8266 程式庫
- 光線感測韌體使用 Wire 直接存取 I²C 暫存器，針對本專題測試的 0x39 器件；不能保證所有 APDS 系列模組通用。
- 將 arduino/sketch_cloud_v4_2/secrets.example.h 複製為同資料夾的 secrets.h，只在本機填入 Wi-Fi 名稱、密碼、IOT A Write API Key、IOT B Channel ID 與 Read API Key。
- 在 Arduino IDE 開啟 sketch_cloud_v4_2.ino。先由老師或熟悉電路者依實際元件確認電氣條件與腳位。公開版保留原韌體 MQ135 與蜂鳴器的停用預設；不能假設任意負載可以直接驅動。

## 控制與報告

| 動作 | 效果 |
| --- | --- |
| 開始監控 | 啟動 Webcam 與環境讀取 |
| 校正頭部 | 記錄自然看螢幕的方向基準 |
| 校正亮度 | 5 秒準備後排入雲端，待 Arduino 回報 |
| 結束監控 | 停止攝影機，寫入停止狀態並整理報告 |
| 開啟報告 | 瀏覽器檢視本機 HTML，可列印為 PDF |

每次監控會在執行所在目錄的 reports/ 建立時間戳記資料夾，包括圖文報告、文字摘要、事件 CSV、雲端取樣 CSV 與圖表 PNG。報告是本機資料，並非自動公開的網站。

## 技術重點

- 固定高度儀表板，避免活動字串變化造成介面跳動。
- 長時間偏離校正方向或手機物件線索，可輸出「可能使用手機」；不等於確定行為或專注程度。
- 光線採用相對基準與開／關不同門檻，降低反覆切換。
- 使用單調時鐘控制間隔，伺服器參考時間輔助雲端資料有效性判斷。
- 非同步網路請求、資料過期及重試狀態。
- HTML 報告包含內嵌圖表，可離線瀏覽。

## 安全、隱私與限制

- 不要提交 config.json、secrets.h、真實報告、校正設定或 Wi-Fi 資訊。.gitignore 只能防止新檔案誤加入，無法清除已經提交的秘密。
- 原型韌體仍使用 setInsecure() 跳過 TLS 伺服器憑證驗證，僅為教學原型，不適合部署到正式環境。
- 影像辨識在本機進行；ThingSpeak 傳送的是推測狀態與設定等，不會主動上傳 Webcam 畫面。
- MQ135 原始值不是 ppm 或 AQI，光線原始值不是 lux；本系統並非安全警報器或醫療量測設備。
- 雲端可能漏掉短暫事件，不能用取樣筆數推論實際事件總數。手機使用推測也可能誤判閱讀紙本或看向其他方向。
- 公開版已分離設定、做過 Python 靜態驗證與離線測試；尚未對公開版進行實體 D1 mini 刷寫、完整 Windows 安裝及端到端驗證。

## 專案結構

    python/                         桌面程式、設定範例
    arduino/sketch_cloud_v4_2/      韌體、私人設定範例
    docs/                           專題說明、欄位對照
    screenshots/                    模擬介面預覽
    examples/                       模擬 HTML 報告
    tests/                          離線測試
    requirements.txt                建議 Python 安裝組合
    CHANGELOG.md                    版本摘要

本專題使用第三方元件及開源程式庫，依各自授權使用。專案本身暫未指定再授權條款；公開可閱讀不代表任意重製或散布的許可。
