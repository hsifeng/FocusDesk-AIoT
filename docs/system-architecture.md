# 系統架構與 ThingSpeak 欄位

| 通道 | 寫入者 | 讀取者 | 名目間隔 |
|---|---|---|---|
| IOT A 環境資料 | ESP8266 | Python | 上傳 20 秒、讀取 3 秒 |
| IOT B AI 與控制 | Python | ESP8266 | 上傳 20 秒、讀取 15 秒 |

實際間隔受網路、請求完成時間與韌體排程影響。Arduino 讀取 IOT B 時會確認雲端時間戳是否足夠新。韌體使用 HTTPS，但原型停用了憑證驗證；不是正式安全架構。

## IOT A：環境及硬體狀態

| Field | 欄位建議名稱 | 內容 |
|---|---|---|
| 1 | Light Raw | 光線原始值 |
| 2 | MQ135 Raw | ADC 原始值；功能停用則無值 |
| 3 | Sound Trigger | 0 或 1：聲音觸發取樣 |
| 4 | Light LED | 0 或 1：光線提醒燈輸出 |
| 5 | Sound LED | 0 或 1：聲音提醒燈輸出 |
| 6 | Buzzer | 0 或 1：取樣時提示音輸出 |
| 7 | AI Status Echo | Arduino 最近接受的 IOT B 狀態；可能為 -1（未知） |
| 8 | System Enabled | 0 或 1：硬體系統狀態 |

校正回報附在 ThingSpeak 的 status 字串：L4_<revision>_<calibrated>_<baseline>_<on>_<off>_<busy>。這不是額外的 Field。

## IOT B：AI、監控狀態及校正

| Field | 欄位建議名稱 | 內容 |
|---|---|---|
| 1 | Activity Status | 1：可能使用手機；2：無手機提醒；3：停止 |
| 2 | Reserved | 舊版角度欄位；V6.7 不送值 |
| 3 | Possible Phone Events | 本機推測手機事件累計次數 |
| 4 | Monitoring Active | 1：監控中；0：停止 |
| 5 | Light On Percent | 相對亮度開燈門檻，預設 50% |
| 6 | Light Off Percent | 相對亮度關燈門檻，預設 70% |
| 7 | Calibration ID | 校正指令識別碼 |
| 8 | Settings Revision | 設定版本識別碼 |

使用兩個 Channel 的原因是分離資料方向及寫入者，讓 AI 活動結果與硬體回報能獨立取樣。

## 原型硬體配置摘要

以下為 V4.2 韌體中的訊號定義，不是可直接照抄的接線施工圖。實際板型、模組腳位及電氣條件需另外確認。

| 模組 | 功能／韌體訊號 |
|---|---|
| Wemos D1 mini / ESP8266 | 控制及 Wi-Fi |
| I²C 亮度感測器（本專題測試地址 0x39） | SDA/SCL（依板型預設定義） |
| 聲音感測器 | D0 |
| VS1838B 類 IR 接收器 | D5 |
| LED1 / LED2 | D6 / D7 |
| MQ135 | A0（公開版停用） |
| 主動式蜂鳴器 | D8（公開版停用） |

電路配置由老師或熟悉電路者依實際元件確認。不應將 5V 訊號直接接到未驗證容許電壓的 GPIO／ADC，也不應假設蜂鳴器可安全由 GPIO 直接驅動。不要以煙霧或危險氣體做測試。本專案不作為緊急警報器。

## 遙控器（原測試 NEC 碼）

- CH：切換系統狀態。
- 1：切換光線提醒燈並進入手動模式。
- 2：切換聲音提醒燈並進入手動模式。
- 3：切換提示通知。
- 4：恢復自動模式。

不同遙控器的碼可能不同，應實際確認，不保證通用。
