# YMB P-Cut Windows 版

## 給同事的安裝與操作文件

[下載 YMB P-Cut Windows 版安裝與使用說明書（Word）](docs/YMB-P-Cut-Windows-安裝與使用說明書.docx)

## 說明書

- [從 GitHub 下載、安裝、更新與交接](從GitHub安裝說明-Windows.md)
- [完整程式使用說明書](程式使用說明書-Windows.md)

## 支援環境

- Windows 10 或 Windows 11，64 位元。
- 建議至少 16 GB 記憶體與 20 GB 可用空間；長直播和大量成片需要更多空間。
- 安裝時需要網路，用來取得 Python、FFmpeg、Python 套件和 Whisper 模型。
- 影片轉錄、剪輯與渲染都在本機執行。只有使用者確認 AI 規劃時，所選逐字稿及選填的抽樣畫面才會送至 OpenAI API。

## 第一次安裝

1. 依照[從 GitHub 安裝說明](從GitHub安裝說明-Windows.md)，從 `windows-pc` 分支下載 ZIP 並完整解壓縮，不能直接在 ZIP 裡執行。
2. 雙擊 **安裝 Windows.bat**。
3. Windows 若詢問是否允許 PowerShell 或 winget 安裝 Python／FFmpeg，請允許。
4. 安裝完成後雙擊 **開始 Windows.bat**。

安裝程式也會在桌面建立 **YMB P-Cut** 捷徑。

平常操作只需雙擊 **開始 Windows.bat**。要檢查環境時雙擊 **檢查環境 Windows.bat**。

## Windows 與 Mac 版本差異

- Windows 不支援 Apple MLX，因此使用 OpenAI Whisper `small` 作為預設本機轉錄模型，也可在介面改選 `medium`。
- OpenAI API 金鑰保存於 Windows 認證管理員，不會寫入專案檔案。
- 專案預設放在 `%USERPROFILE%\Documents\YMB P-Cut Projects`。
- 程式設定放在 `%APPDATA%\YMB P-Cut\settings.json`。
- 輸出格式與 Mac 版相同：1080×1920、H.264／AAC MP4、ASS 中文字幕與來源時間碼 manifest。

## 交接

把程式資料夾交給下一位同仁後，對方在自己的 Windows 電腦重新執行 **安裝 Windows.bat**。專案資料請另外複製或放在公司允許的共享磁碟；API 金鑰必須由接手者在自己的 Windows 認證管理員重新保存。

## 常見問題

- **找不到 FFmpeg**：重新開機後再執行一次「安裝 Windows.bat」。
- **程式沒有出現**：查看程式資料夾內的 `gui.log`。
- **轉錄很慢**：Windows 版目前使用 CPU Whisper，實際速度取決於處理器；尚未實作 NVIDIA CUDA 自動設定。
- **Windows SmartScreen 提醒**：這個版本是批次檔和 Python 原始碼，尚未製作簽章安裝程式。請只從公司核准的 GitHub 倉庫下載。

