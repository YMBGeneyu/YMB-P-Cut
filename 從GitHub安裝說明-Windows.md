# YMB P-Cut：從 GitHub 安裝 Windows 版

這份說明提供給第一次安裝的同仁。全程使用視窗與滑鼠，不需要輸入終端機指令。

## 一、安裝前準備

請先確認：

- Windows 10 或 Windows 11，64 位元。
- 使用公司允許的電腦及網路。
- C 槽至少保留 20 GB 空間；長直播與大量成片需要更多空間。
- 安裝時保持網路連線，並先關閉正在執行的舊版 YMB P-Cut。
- 如果公司電腦限制安裝軟體，需要請資訊人員協助允許 Python、FFmpeg、PowerShell 與 winget。

安裝會取得 Python、FFmpeg、Whisper 及必要套件。Whisper 模型下載不會上傳公司影片。

## 二、從 GitHub 下載正確版本

Windows 版固定使用 `windows-pc` 分支：

<https://github.com/YMBGeneyu/YMB-P-Cut/tree/windows-pc>

依序操作：

1. 打開上方網址。
2. 確認頁面左上方分支顯示 **windows-pc**。
3. 按綠色 **Code** 按鈕。
4. 按 **Download ZIP**。
5. 等瀏覽器下載完成，通常會得到類似 `YMB-P-Cut-windows-pc.zip` 的檔案。

不要下載 `main` 分支；`main` 是 Mac 版。

## 三、完整解壓縮

1. 在下載資料夾找到 ZIP。
2. 對 ZIP 按右鍵，選擇 **解壓縮全部**。
3. 建議解壓縮到簡單的位置，例如：

   ```text
   C:\YMB-P-Cut
   ```

4. 打開解壓縮後的資料夾，確認看得到：

   ```text
   安裝 Windows.bat
   開始 Windows.bat
   檢查環境 Windows.bat
   gui.py
   factory.py
   ```

不能直接在 ZIP 預覽視窗裡執行安裝，也不要只把一個 BAT 檔拖出來。

## 四、第一次安裝

1. 雙擊 **安裝 Windows.bat**。
2. 如果 Windows SmartScreen 顯示保護提示，先確認檔案確實來自公司核准的 GitHub 倉庫，再按 **其他資訊 → 仍要執行**。
3. 如果 Windows 詢問是否允許 PowerShell、Python 或 FFmpeg 進行變更，按 **是**。
4. 安裝視窗會依序處理：

   - Python 3.11
   - FFmpeg 與 FFprobe
   - YMB P-Cut 專用 `.venv`
   - Whisper、OpenCC、Keyring 等套件
   - Whisper small 本機轉錄模型
   - 環境檢查

5. 安裝期間不要關閉黑色或藍色視窗。下載與安裝可能需要一段時間。
6. 看到「安裝完成」及「已建立桌面捷徑：YMB P-Cut」後，按任意鍵關閉。

## 五、第一次啟動

安裝完成後可使用其中一種方式：

- 雙擊桌面上的 **YMB P-Cut**。
- 打開程式資料夾，雙擊 **開始 Windows.bat**。

如果程式沒有出現：

1. 雙擊 **檢查環境 Windows.bat**。
2. 保留畫面中標示 `✗` 的項目。
3. 查看程式資料夾內的 `gui.log`。
4. 把錯誤文字或截圖交給維護人員；不要把 OpenAI API 金鑰一起傳出去。

## 六、確認安裝成功

啟動程式後，按右上方的 **環境檢查**。以下項目應顯示 `✓`：

- Python 環境
- 視窗套件
- openai-whisper
- torch
- opencc-python-reimplemented
- keyring
- 轉錄模型完整性
- FFmpeg
- FFprobe
- 繁體中文字體
- 專案資料夾寫入

完成後即可依 [程式使用說明書-Windows.md](程式使用說明書-Windows.md) 建立第一個專案。

## 七、更新到新版

建議用以下方式更新，避免覆蓋失敗後無法回復：

1. 關閉 YMB P-Cut。
2. 再次從 `windows-pc` 分支下載新版 ZIP。
3. 解壓縮到一個新的程式資料夾，例如：

   ```text
   C:\YMB-P-Cut-new
   ```

4. 在新資料夾執行 **安裝 Windows.bat**。
5. 啟動新版，確認可以看到原本專案並通過環境檢查。
6. 確認新版可用後，才刪除舊的程式資料夾與舊桌面捷徑。

專案預設放在：

```text
%USERPROFILE%\Documents\YMB P-Cut Projects
```

它和程式資料夾分開，更新程式不應刪除專案。不過更新前仍建議備份重要專案。

## 八、換電腦或交接

新電腦需要：

1. 重新從 GitHub 下載 `windows-pc` 分支。
2. 重新執行 **安裝 Windows.bat**。
3. 複製完整的 `YMB P-Cut Projects` 專案資料夾，或在程式裡指定公司允許的共享位置。
4. 由接手者重新輸入 OpenAI API 金鑰。

API 金鑰放在每台電腦自己的 Windows 認證管理員，不會跟著程式或專案資料夾移動。

## 九、移除程式

1. 關閉 YMB P-Cut。
2. 刪除桌面的 **YMB P-Cut** 捷徑。
3. 刪除程式資料夾。
4. 如不再需要，可由 Windows「已安裝的應用程式」移除 Python 3.11 與 FFmpeg。

刪除程式資料夾不會自動刪除 `Documents\YMB P-Cut Projects`。請先確認專案是否仍需保留。

## 十、常見安裝問題

### 找不到 winget

從 Microsoft Store 安裝或更新「應用程式安裝程式」，重新開機後再執行安裝。

### 找不到 FFmpeg 或 FFprobe

重新開機，再執行一次 **安裝 Windows.bat**。若仍失敗，把 **檢查環境 Windows.bat** 的結果交給資訊人員。

### PowerShell 被公司政策封鎖

不要自行關閉公司安全設定。請資訊人員依公司政策執行 `安裝 Windows.ps1` 或預先安裝必要元件。

### 安裝套件時網路錯誤

確認公司 Proxy、防火牆或 VPN 是否允許 Python 套件與模型下載，網路恢復後重新執行安裝即可。

### 防毒軟體隔離 BAT 或 Python

確認下載來源是公司 GitHub 倉庫，將隔離紀錄交給資訊人員處理。不要從不明網站下載替代執行檔。

